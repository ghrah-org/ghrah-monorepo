import asyncio
import base64
import hashlib
import json
import os
import secrets
import signal
import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import asdict
from multiprocessing import Pipe
from pathlib import Path
from zipfile import ZipFile

import pytest
from aiohttp import web
from core_executor_fixture import CONTRACT, REF
from fixture_manifest import load_manifest
from ghrah.agents.ask import ASK
from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection
from ghrah_service_manager.services import ServiceManager

ROOT = Path(__file__).resolve().parents[2]
YAML = """
format: ghrah.ability-definition
schema_version: '1'
identity: {namespace: demo, name: echo, version: '0.1.0'}
title: Echo
description: A process boundary test.
members:
  operations:
    echo:
      title: Echo
      description: Return the data received across the process boundary.
      entry: operations/echo.py
      input_schema:
        type: object
        properties: {text: {type: string}}
        required: [text]
        additionalProperties: false
      output_schema:
        type: object
        properties: {text: {type: string}, pid: {type: integer}, turn_id: {type: string}}
        required: [text, pid, turn_id]
        additionalProperties: false
"""


def _manifest(tmp_path: Path, model_url: str) -> Path:
    definition = tmp_path / "ability.yaml"
    definition.write_bytes(YAML.encode())
    component = tmp_path / "executor.toml"
    component.write_text(
        f"""
schema = 1
id = "executor-fixture"
version = "0.1.0"
[build]
[providers.echo-executor]
module = "core_executor_fixture"
provider = "executor"
kind = "executor"
requires_ready = ["core-runtime"]
[providers.echo-executor.schemes.echo]
contract = "{CONTRACT}"
actions = ["execute"]
[providers.echo-executor.schemes.lifecycle]
contract = "ghrah.service-lifecycle/v1"
actions = ["publish"]
[providers.echo-executor.bindings.echo]
path = "/scheme/test/echo"
scheme = "echo"
scope = "system"
namespace = "system"
[providers.operator]
module = "core_executor_fixture"
provider = "operator"
kind = "operator"
[providers.operator.schemes.echo]
contract = "{CONTRACT}"
actions = ["execute"]
[providers.responder]
module = "core_executor_fixture"
provider = "responder"
kind = "operator"
[providers.responder.schemes.echo]
contract = "{CONTRACT}"
actions = ["execute"]
""",
        encoding="utf-8",
    )
    components = [
        str(ROOT / entry) for entry in ("ghrah-kernel/component.toml", "ghrah-core/component.toml")
    ]
    components.append(str(component))
    manifest = tmp_path / "headless-core.toml"
    manifest.write_text(
        f"""
schema = 1
version = "test-runtime"
services = ["names", "core-runtime"]
components = {json.dumps(components)}
[settings.core-runtime]
data_dir = {json.dumps(str(tmp_path / "core"))}
ability_install_root = {json.dumps(str(tmp_path / "abilities"))}
model_url = {json.dumps(model_url)}
model_name = "test-model"
[settings.core-runtime.executors.echo-executor]
path = "/scheme/test/echo"
contract = "{CONTRACT}"
[[settings.core-runtime.executors.echo-executor.packages]]
package = "{REF.package}"
version = "{REF.version}"
definition = {json.dumps(str(definition))}
digest = "sha256:{hashlib.sha256(definition.read_bytes()).hexdigest()}"
readonly = ["echo"]
[[access]]
subject = "echo-executor"
resource = "core-runtime"
actions = ["register_executor"]
[[access]]
subject = "core-runtime"
resource = "echo-executor"
actions = ["execute"]
[[access]]
subject = "operator"
resource = "core-runtime"
actions = [
  "agent_list", "ability_revoke", "open_branch", "grant_tool", "bind_tool", "run_turn", "read_turn",
  "tool_configuration", "register_executor", "read_human_input",
  # 即使误配了控制权限，命名入口也不能发放 Init 专用动作。
  "admit_executor", "withdraw_executor",
  "catalog_list", "catalog_member", "catalog_reload", "catalog_import_status",
  "import_begin", "import_append", "import_finish", "import_abort",
]
[[access]]
subject = "responder"
resource = "core-runtime"
actions = ["catalog_list"]
""",
        encoding="utf-8",
    )
    return manifest


async def test_core_runs_without_ui_and_routes_to_restarted_process(tmp_path, monkeypatch):
    # Kernel launches the test host as a fresh interpreter with this fixture on its module path.
    paths = [str(Path(__file__).parent), *[str(path) for path in ROOT.glob("ghrah-*/src")]]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    requests, replies = {}, {}

    async def model(request):
        received = await request.json()
        messages = received["messages"]
        prompt = next(item["content"] for item in reversed(messages) if item["role"] == "user")
        functions = received.get("tools", [])
        if messages[-1]["role"] == "tool":
            replies[prompt] = json.loads(messages[-1]["content"])
            message = {"content": "收到工具结果"}
        else:
            requests[prompt] = functions
            if prompt.startswith("文本"):
                message = {"content": f"收到：{prompt}"}
            else:
                alias = "branch_info" if prompt == "会话信息" else "send"
                arguments = {} if alias == "branch_info" else {"text": prompt}
                message = {
                    "tool_calls": [
                        {
                            "id": "call-" + str(len(requests)),
                            "type": "function",
                            "function": {"name": alias, "arguments": json.dumps(arguments)},
                        }
                    ]
                }
        return web.json_response({"choices": [{"message": message}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", model)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        distribution = load_manifest(
            _manifest(tmp_path, f"http://127.0.0.1:{server.addresses[0][1]}/v1/chat/completions")
        )
        await _exercise(distribution, tmp_path, requests, replies)
    finally:
        await server.cleanup()


@asynccontextmanager
async def _core_host(distribution):
    catalog, _ = host_configuration(distribution.host)
    kernel = Kernel(launch_catalog=catalog, version=distribution.version)
    clients = []

    async def connect(name, role):
        own, peer = Pipe()
        token = secrets.token_hex(16)
        kernel.attach_caller(
            peer,
            token,
            role,
            principal=Subject("ghrah", name, "service").ref,
            resolution_scope="system",
        )
        client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own))))
        clients.append(client)
        await client.hello(token, requires_ns_root=role != "bootstrap")
        return client

    watch = manager = None
    try:
        admin = await connect("init", "bootstrap")
        manager = ServiceManager(admin, distribution.services, names=distribution.names)
        await manager.boot(distribution.initial, agent_subject=None)
        watch = asyncio.create_task(manager.watch())
        yield manager, connect
    finally:
        if watch is not None:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
        if manager is not None:
            await manager.shutdown()
        await kernel.aclose()
        await asyncio.gather(*(client.aclose() for client in clients))
    assert kernel.report()["stats"]["domains_live"] == 0


async def test_core_publishes_headless_ability_management_and_installs_skill(tmp_path):
    distribution = load_manifest(_manifest(tmp_path, "http://127.0.0.1:1/unused"))
    archive = tmp_path / "sample.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "SKILL.md", "---\nname: sample\ndescription: Sample content\n---\n# Sample\n"
        )
    ref = {"package": "sample", "version": "0.1.0", "member": "sample"}
    async with _core_host(distribution) as (manager, connect):
        assert {
            name for name, item in manager.runtime_status().items() if item["phase"] == "ready"
        } == {
            "names",
            "core-runtime",
        }
        responder = await connect("responder", "peer")
        with pytest.raises(RemoteError):
            await responder.open("/scheme/ability/default", actions=["import_begin"])

        operator = await connect("operator", "peer")
        handle = await operator.open("/scheme/ability/default")
        assert (await operator.call(handle, "catalog_import_status", {}))["enabled"]
        token = (await operator.call(handle, "import_begin", {"filename": archive.name}))[
            "upload_id"
        ]
        await operator.call(
            handle,
            "import_append",
            {
                "upload_id": token,
                "data": base64.b64encode(archive.read_bytes()).decode(),
            },
        )
        receipt = await operator.call(handle, "import_finish", {"upload_id": token})
        assert receipt["full_name"] == ref["package"] and receipt["version"] == ref["version"]
        member = await operator.call(handle, "catalog_member", {"ref": ref})
        assert member["ref"] == ref and member["type"] == "skill"
        reloaded = await operator.call(
            handle, "catalog_reload", {"package": "sample", "version": "0.1.0"}
        )
        assert reloaded["package_digest"] == receipt["package_digest"]
        await manager.disable("core-runtime")
        await manager.enable("core-runtime")
        reopened = await operator.open("/scheme/ability/default")
        assert await operator.call(reopened, "catalog_member", {"ref": ref}) == member


async def _operator_calls(manager, operator):
    assert set(manager._running["core-runtime"].handles) == {"agent", "ability", "message"}
    agent = await operator.open("/scheme/agent/default")
    ability = await operator.open("/scheme/ability/default")
    message = await operator.open("/scheme/message/default")

    async def call(action, **args):
        if action in {"agent_list", "open_branch", "read_turn"}:
            handle = agent
        elif action in {"run_turn", "read_human_input"}:
            handle = message
        else:
            handle = ability
        return await operator.call(handle, action, args)

    return call


async def _exercise(distribution, tmp_path, requests, replies):
    async with _core_host(distribution) as (manager, connect):
        original_core = manager.runtime_status()["core-runtime"]
        assert {
            name for name, item in manager.runtime_status().items() if item["phase"] == "ready"
        } == {"names", "core-runtime"}
        operator = await connect("operator", "peer")
        call = await _operator_calls(manager, operator)
        for path in ("/scheme/core/runtime", "/scheme/core/executors"):
            with pytest.raises(RemoteError):
                await operator.open(path)
        for action in ("admit_executor", "withdraw_executor", "run_turn"):
            with pytest.raises(RemoteError):
                await operator.open("/scheme/ability/default", actions=[action])
        with pytest.raises(RemoteError) as denied:
            await call("register_executor", contract=CONTRACT, refs=[asdict(REF)])
        assert denied.value.code == "ACCESS_DENIED"

        async def branch(name):
            return (await call("open_branch", name=name, request_id=name))["branch_id"]

        async def turn(branch_id, request_id, text):
            args = dict(branch_id=branch_id, request_id=request_id, text=text)
            result = await call("run_turn", **args)
            assert result["delivery"]["state"] == "completed", result
            assert result["message"]["room"] is None
            assert result["delivery"]["branch_id"] == branch_id
            assert "session_id" not in result["delivery"]
            assert await call("read_turn", turn_id=result["turn_id"]) == result
            return result

        plain = await branch("plain")
        assert (await turn(plain, "plain-1", "文本一"))["reply"]["text"] == "收到：文本一"
        assert requests["文本一"] == []
        with pytest.raises(RemoteError) as missing:
            await call(
                "grant_tool", ref={"package": "ghrah.fs", "version": "0.1.0", "member": "read_file"}
            )
        assert missing.value.code == "ABILITY_MEMBER_NOT_FOUND"
        info = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
        for name, ref in (("send", asdict(REF)), ("branch_info", info)):
            await call("grant_tool", ref=ref)
            await call("bind_tool", ref=ref, name=name)
        with pytest.raises(RemoteError) as conflict:
            await call("bind_tool", ref=info, name="send")
        assert conflict.value.code == "TOOL_NAME_CONFLICT"
        tools = await branch("tools")
        await turn(tools, "session-info", "会话信息")
        assert replies["会话信息"]["agent"]["name"]
        await turn(tools, "before-start", "启动前")
        assert replies["启动前"] == {"error": "TOOL_UNAVAILABLE"}

        first = await manager.start("echo-executor")
        assert first["pid"] not in (original_core["pid"], os.getpid())
        payload = dict(
            branch_id=tools, request_id="online", blocks=[{"type": "text", "text": "在线"}]
        )
        with pytest.raises(RemoteError) as invalid:
            await call("run_turn", **payload, text="另一条消息")
        assert invalid.value.code == "INVALID_ARGUMENT"
        online = await call("run_turn", **payload)
        assert online["message"]["room"] is None
        assert online["message"]["text"] == "在线"
        assert online["delivery"]["state"] == "completed"
        assert await call("run_turn", **payload) == online
        assert await call("read_turn", turn_id=online["turn_id"]) == online
        assert replies["在线"] == {
            "text": "在线",
            "pid": first["pid"],
            "turn_id": online["turn_id"],
        }
        if os.name != "nt":
            os.kill(first["pid"], signal.SIGKILL)
            async with asyncio.timeout(5):
                while manager.runtime_status()["echo-executor"]["pid"] is not None:
                    await asyncio.sleep(0.02)
        else:
            await manager.stop("echo-executor")
        assert not next(
            row
            for row in (await call("tool_configuration", branch_id=tools))["tools"]
            if row["name"] == "send"
        )["executor_registered"]
        await turn(tools, "offline", "掉线后")
        assert replies["掉线后"] == {"error": "TOOL_UNAVAILABLE"}

        second = await manager.start("echo-executor")
        assert second["instance_id"] != first["instance_id"]
        rejoined = await turn(tools, "rejoin", "重连后")
        assert replies["重连后"] == {
            "text": "重连后",
            "pid": second["pid"],
            "turn_id": rejoined["turn_id"],
        }
        assert requests["启动前"] == requests["在线"] == requests["掉线后"] == requests["重连后"]
        assert (
            manager.runtime_status()["core-runtime"]["instance_id"] == original_core["instance_id"]
        )
        await turn(plain, "plain-2", "文本二")
        assert requests["文本二"] == requests["在线"]
        with closing(sqlite3.connect(tmp_path / "core" / "core.sqlite3")) as db:
            rows = db.execute(
                "SELECT result FROM managed_tool_calls WHERE turn_id = ?", (rejoined["turn_id"],)
            ).fetchall()
        assert [json.loads(row[0]) for row in rows] == [replies["重连后"]]
        assert set(manager._running["core-runtime"].handles) == {"agent", "ability", "message"}
        (agent,) = (await call("agent_list"))["items"]
        assert await call("ability_revoke", agent_id=agent["agent_id"], ref=asdict(REF)) == {
            "allowed": False
        }
        await turn(tools, "revoked", "文本撤权后")
        assert [tool["function"]["name"] for tool in requests["文本撤权后"]] == ["branch_info"]


@pytest.mark.parametrize("answer_channel", [True, False], ids=["independent-reply", "no-channel"])
async def test_core_ask_waits_and_resumes_through_independent_input(
    tmp_path, monkeypatch, answer_channel
):
    paths = [str(Path(__file__).parent), *[str(path) for path in ROOT.glob("ghrah-*/src")]]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    questions = [{"id": "destination", "kind": "text", "prompt": "去哪里？"}]
    answers = [{"id": "destination", "text": "上海"}]
    received = []
    functions = []

    async def model(request):
        body = await request.json()
        last = body["messages"][-1]
        if last["role"] == "tool":
            received.append((last["tool_call_id"], json.loads(last["content"])))
            message = {"content": "查询完成"}
        elif last["content"] == "询问目的地":
            functions.append([item["function"]["name"] for item in body["tools"]])
            message = {
                "tool_calls": [
                    {
                        "id": "original-ask",
                        "type": "function",
                        "function": {
                            "name": "ask",
                            "arguments": json.dumps({"questions": questions}),
                        },
                    }
                ]
            }
        else:
            message = {"content": "文本照常完成"}
        return web.json_response({"choices": [{"message": message}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", model)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = _manifest(
            tmp_path, f"http://127.0.0.1:{server.addresses[0][1]}/v1/chat/completions"
        )
        if answer_channel:
            with manifest.open("a") as file:
                file.write("""
[[access]]
subject = "responder"
resource = "core-runtime"
actions = ["read_human_input", "respond_human_input"]
""")
        async with _core_host(load_manifest(manifest)) as (manager, connect):
            assert {
                name
                for name, state in manager.runtime_status().items()
                if state["phase"] == "ready"
            } == {"names", "core-runtime"}
            operator = await connect("operator", "peer")
            path = "/scheme/message/default"
            call = await _operator_calls(manager, operator)
            await call("grant_tool", ref=asdict(ASK))
            await call("bind_tool", ref=asdict(ASK), name="ask")
            branch = (await call("open_branch", name="ask", request_id="ask"))["branch_id"]
            other = (await call("open_branch", name="other", request_id="other"))["branch_id"]
            turn = await call(
                "run_turn", branch_id=branch, request_id="question", text="询问目的地"
            )
            assert turn["message"]["room"] is None
            assert functions == [["ask"]]
            turn_id = turn["turn_id"]
            target = {"branch_id": branch, "turn_id": turn_id}
            if not answer_channel:
                assert turn["delivery"]["state"] == "completed"
                assert received == [("original-ask", {"error": "HUMAN_INPUT_UNAVAILABLE"})]
                with pytest.raises(RemoteError) as missing:
                    await call("read_human_input", **target)
                assert missing.value.code == "NOT_FOUND"
                return

            assert turn["delivery"]["state"] == "paused"
            assert turn["delivery"]["error"] == "WAITING_HUMAN_INPUT"
            request = await call("read_human_input", **target)
            assert request["status"] == "pending"
            assert request["call_id"] == "original-ask" and request["turn_id"] == turn_id
            assert request["prompt"] == {"questions": questions}
            assert not received
            plain = await call("run_turn", branch_id=other, request_id="plain", text="纯文本")
            assert plain["reply"]["text"] == "文本照常完成"
            with pytest.raises(RemoteError) as denied:
                await operator.open(path, actions=["respond_human_input"])
            assert denied.value.code == "ACCESS_DENIED"

            await manager.stop("core-runtime")
            await manager.start("core-runtime")
            call = await _operator_calls(manager, operator)
            assert await call("read_human_input", **target) == request
            responder = await connect("responder", "peer")
            answer_handle = await responder.open(path, actions=["respond_human_input"])
            payload = {**target, "request_id": request["request_id"], "answers": answers}
            for change, expected in (
                ({"branch_id": other}, "NOT_FOUND"),
                ({"turn_id": plain["turn_id"]}, "NOT_FOUND"),
                ({"answers": []}, "INVALID_ARGUMENT"),
            ):
                with pytest.raises(RemoteError) as rejected:
                    await responder.call(
                        answer_handle, "respond_human_input", {**payload, **change}
                    )
                assert rejected.value.code == expected
            assert (await call("read_human_input", **target))["status"] == "pending"
            receipts = await asyncio.gather(
                *(responder.call(answer_handle, "respond_human_input", payload) for _ in range(2))
            )
            assert receipts == [dict(request_id=request["request_id"], status="responded")] * 2

            async with asyncio.timeout(5):
                while (resumed := await call("read_turn", turn_id=turn_id))["reply"] is None:
                    await asyncio.sleep(0.02)
            assert resumed["reply"]["text"] == "查询完成"
            assert resumed["delivery"]["execution_generation"] == 2
            assert (await call("read_human_input", **target))["status"] == "responded"
            with pytest.raises(RemoteError) as conflict:
                await responder.call(
                    answer_handle, "respond_human_input", {**payload, "answers": None}
                )
            assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
            assert functions == [["ask"]]
            assert received == [("original-ask", {**receipts[0], "answers": answers})]
            with closing(sqlite3.connect(tmp_path / "core/core.sqlite3")) as db:
                ((call_id, state, result),) = db.execute(
                    "SELECT call_id, state, result FROM managed_tool_calls WHERE turn_id = ?",
                    (turn_id,),
                ).fetchall()
                assert (call_id, state, json.loads(result)) == (
                    "original-ask",
                    "returned",
                    received[0][1],
                )
    finally:
        await server.cleanup()
