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
from ghrah.agent_management import ACTIONS as AGENT_ACTIONS
from ghrah.message_management import ACTIONS as MESSAGE_ACTIONS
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
requires_ready = ["core-abilities"]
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
        str(ROOT / entry)
        for entry in ("ghrah-kernel/component.toml", "ghrah-core/core-management.toml")
    ]
    components.append(str(component))
    manifest = tmp_path / "headless-core.toml"
    manifest.write_text(
        f"""
schema = 1
version = "test-runtime"
services = ["names", "core-abilities"]
components = {json.dumps(components)}
[ready_dependencies]
core-abilities = ["names"]
[settings.core-abilities]
turn_slots = 1
max_turn_slots = 1
data_dir = {json.dumps(str(tmp_path / "core"))}
ability_install_root = {json.dumps(str(tmp_path / "abilities"))}
model_url = {json.dumps(model_url)}
model_name = "test-model"
[settings.core-abilities.executors.echo-executor]
path = "/scheme/test/echo"
contract = "{CONTRACT}"
[[settings.core-abilities.executors.echo-executor.packages]]
package = "{REF.package}"
version = "{REF.version}"
definition = {json.dumps(str(definition))}
digest = "sha256:{hashlib.sha256(definition.read_bytes()).hexdigest()}"
readonly = ["echo"]
[[access]]
subject = "echo-executor"
resource = "core-abilities"
actions = ["register_executor"]
[[access]]
subject = "core-abilities"
resource = "echo-executor"
actions = ["execute"]
[[access]]
subject = "operator"
resource = "core-abilities"
actions = [
  "agent_create", "agent_get", "agent_start", "agent_branch_create", "agent_branch_configuration",
  "agent_list",
  "ability_revoke", "ability_grant", "ability_bind", "message_send", "message_get",
  "register_executor",
  # 即使误配了控制权限，命名入口也不能发放 Init 专用动作。
  "admit_executor", "withdraw_executor",
  "catalog_list", "catalog_member", "catalog_reload", "catalog_import_status",
  "import_begin", "import_append", "import_finish", "import_abort",
]
[[access]]
subject = "responder"
resource = "core-abilities"
actions = ["catalog_list"]
""",
        encoding="utf-8",
    )
    return manifest


async def test_core_runs_without_ui_and_routes_to_restarted_process(tmp_path, monkeypatch):
    # Kernel launches the test host as a fresh interpreter with this fixture on its module path.
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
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
            "core-abilities",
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
        # 即使网关未收到完成回执，迟到的取消也不能删除已安装的版本。
        with pytest.raises(RemoteError) as late:
            await operator.call(handle, "import_abort", {"upload_id": token})
        assert late.value.code == "NOT_FOUND"
        member = await operator.call(handle, "catalog_member", {"ref": ref})
        assert member["ref"] == ref and member["type"] == "skill"
        reloaded = await operator.call(
            handle, "catalog_reload", {"package": "sample", "version": "0.1.0"}
        )
        assert reloaded["package_digest"] == receipt["package_digest"]
        await manager.disable("core-abilities")
        await manager.enable("core-abilities")
        reopened = await operator.open("/scheme/ability/default")
        assert await operator.call(reopened, "catalog_member", {"ref": ref}) == member


async def _operator_calls(operator):
    agent = await operator.open("/scheme/agent/default")
    ability = await operator.open("/scheme/ability/default")
    message = await operator.open("/scheme/message/default")

    async def call(action, **args):
        if action in AGENT_ACTIONS:
            handle = agent
        elif action in MESSAGE_ACTIONS:
            handle = message
        else:
            handle = ability
        return await operator.call(handle, action, args)

    receipt = await call(
        "agent_create",
        request_id="operator-agent",
        name="Agent",
        abilities=[
            {
                "package": "ghrah.core",
                "version": "0.1.0",
                "member": "conversation",
                "kind": "operation",
            }
        ],
    )
    lookup = {"agent_id": receipt["agent_id"]}
    state = await call("agent_get", **lookup)
    instance = state["instance_id"]
    if instance is None:
        started = await call(
            "agent_start",
            **lookup,
            instance_id=secrets.token_hex(16),
            expected_revision=state["config_revision"],
        )
        instance = started["instance_id"]
    return {**lookup, "branch_id": state["default_branch_id"], "agent_instance_id": instance}, call


async def _send_turn(call, target, request_id, **content):
    sent = await call("message_send", targets=[target], client_request_id=request_id, **content)
    query = {"message_id": sent["message_id"], "delivery_id": sent["deliveries"][0]["delivery_id"]}
    async with asyncio.timeout(8):
        while True:
            response = await call("message_get", **query)
            current = response.get("turn") or response["delivery"]
            if current["state"] not in ("pending", "processing", "resume_queued"):
                break
            await asyncio.sleep(0.02)
    assert current["state"] == "completed", response
    assert current["branch_id"] == target["branch_id"]
    assert "session_id" not in current and "room_id" not in current
    assert await call("message_get", turn_id=current["turn_id"]) == response
    return current


async def _exercise(distribution, tmp_path, requests, replies):
    async with _core_host(distribution) as (manager, connect):
        original_core = manager.runtime_status()["core-abilities"]
        assert {
            name for name, item in manager.runtime_status().items() if item["phase"] == "ready"
        } == {"names", "core-abilities"}
        operator = await connect("operator", "peer")
        details, call = await _operator_calls(operator)
        agent = {"agent_id": details["agent_id"]}
        assert [item["agent_id"] for item in (await call("agent_list"))["items"]] == [
            agent["agent_id"]
        ]
        for path in ("/scheme/core/runtime", "/scheme/core/executors"):
            with pytest.raises(RemoteError):
                await operator.open(path)
        for action in ("admit_executor", "withdraw_executor", "message_send"):
            with pytest.raises(RemoteError):
                await operator.open("/scheme/ability/default", actions=[action])
        with pytest.raises(RemoteError) as denied:
            await call("register_executor", contract=CONTRACT, refs=[asdict(REF)])
        assert denied.value.code == "ACCESS_DENIED"

        async def branch(name):
            return (await call("agent_branch_create", **agent, name=name, request_id=name))[
                "branch_id"
            ]

        async def turn(branch_id, request_id, text):
            return await _send_turn(call, {**agent, "branch_id": branch_id}, request_id, text=text)

        plain = await branch("plain")
        assert (await turn(plain, "plain-1", "文本一"))["reply"]["text"] == "收到：文本一"
        assert requests["文本一"] == []
        with pytest.raises(RemoteError) as missing:
            await call(
                "ability_grant",
                **agent,
                ref={"package": "ghrah.fs", "version": "0.1.0", "member": "read_file"},
            )
        assert missing.value.code == "TOOL_UNAVAILABLE"
        info = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
        for name, ref in (("send", asdict(REF)), ("branch_info", info)):
            await call("ability_grant", **agent, ref=ref)
            await call("ability_bind", **agent, ref=ref, name=name)
        with pytest.raises(RemoteError) as conflict:
            await call("ability_bind", **agent, ref=info, name="send")
        assert conflict.value.code == "TOOL_NAME_CONFLICT"
        tools = await branch("tools")
        await turn(tools, "session-info", "会话信息")
        assert replies["会话信息"]["agent"]["name"]
        await turn(tools, "before-start", "启动前")
        assert replies["启动前"] == {"error": "TOOL_UNAVAILABLE"}

        first = await manager.start("echo-executor")
        assert first["pid"] not in (original_core["pid"], os.getpid())
        target = {**agent, "branch_id": tools}
        blocks = [{"type": "text", "text": "在线"}]
        with pytest.raises(RemoteError) as invalid:
            await call(
                "message_send",
                targets=[target],
                client_request_id="online",
                blocks=blocks,
                text="另一条消息",
            )
        assert invalid.value.code == "INVALID_ARGUMENT"
        online = await _send_turn(call, target, "online", blocks=blocks)
        assert online["text"] == "在线" and online["blocks"] == blocks
        assert await _send_turn(call, target, "online", blocks=blocks) == online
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
            for row in (await call("agent_branch_configuration", **agent, branch_id=tools))["tools"]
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
            manager.runtime_status()["core-abilities"]["instance_id"]
            == original_core["instance_id"]
        )
        await turn(plain, "plain-2", "文本二")
        assert requests["文本二"] == requests["在线"]
        with closing(sqlite3.connect(tmp_path / "core" / "core.sqlite3")) as db:
            rows = db.execute(
                "SELECT result FROM managed_tool_calls WHERE turn_id = ?", (rejoined["turn_id"],)
            ).fetchall()
        assert [json.loads(row[0]) for row in rows] == [replies["重连后"]]
        assert set(manager._running["core-abilities"].handles) == {
            "agent",
            "ability",
            "message",
            "lifecycle",
        }
        assert await call("ability_revoke", agent_id=agent["agent_id"], ref=asdict(REF)) == {
            "allowed": False
        }
        await turn(tools, "revoked", "文本撤权后")
        assert [tool["function"]["name"] for tool in requests["文本撤权后"]] == ["branch_info"]


@pytest.mark.skipif(os.name == "nt", reason="源码执行器夹具通过 PYTHONPATH 启动")
async def test_shutdown_with_replaced_executor(tmp_path, monkeypatch):
    """真实命名根、Core 与执行器换代后，停机也必须逐域撤回、回收和确认。"""
    await _executor_shutdown(tmp_path, monkeypatch, 3)


async def _executor_shutdown(tmp_path, monkeypatch, rounds):
    from ghrah_service_manager import runtime
    from ghrah_service_manager.bindings import PublicationConflictError

    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    distribution = load_manifest(_manifest(tmp_path, "http://127.0.0.1:1/unused"))
    stop = asyncio.Event()
    domains, records, events = [], {}, []
    original = ServiceManager.boot
    key = "echo-executor"
    path = "/scheme/test/echo"

    async def boot(manager, *args, **kwargs):
        await original(manager, *args, **kwargs)
        client = manager.client
        call = client.call

        async def trace(handle, action, arguments):
            result = await call(handle, action, arguments)
            if action == "spawn" and arguments["service_key"] == key:
                domain = result["domain_id"]
                domains.append(domain)
                records[domain] = ["spawn"]
            if action in ("admit_executor", "withdraw_executor") and arguments["service"] == key:
                records[arguments["domain_id"]].append(action)
            if action == "replace_bindings":
                for change in arguments["changes"]:
                    if change["path"] == path and "revisions" in result:
                        if target := change["target"]:
                            records[target["domain_id"]].append("bound")
                        else:
                            records[change["domain_id"]].append("unbound")
            if action == "publish" and key in manager._running:
                records[manager._running[key].domain_id].append("publish")
            if action == "kill" and arguments["domain"] in records:
                assert result["reaped"]
                records[arguments["domain"]].append("kill")
            if action == "ack_exit" and arguments["domain_id"] in records:
                assert result["confirmed"]
                records[arguments["domain_id"]].append("ack_exit")
            return result

        client.call = trace
        previous = None
        for index in range(rounds):
            current = await manager.start(key)
            assert current["instance_id"] == domains[-1]
            if previous is not None:
                # 用上代身份再次尝试撤回，不能移除已由下一代发布的同一路径。
                stale = manager._publisher.batch(
                    {path: None}, revision={path: previous}, domain=domains[-2]
                )
                with pytest.raises(PublicationConflictError):
                    await manager._publisher.commit(stale)
            previous = manager._publisher.revisions[path]
            if index + 1 < rounds:
                await manager.stop(key)
                assert manager._publisher.revisions[path] == previous + 1
        stop.set()

    monkeypatch.setattr(ServiceManager, "boot", boot)
    monkeypatch.setattr(runtime, "emit", lambda event, **data: events.append((event, data)))
    assert await runtime.run_system(distribution, stop) == 0, events
    [(event, details)] = events
    assert event == "stopped" and details["kernel_exit_code"] == 0
    assert details["services_stopped"] == [key, "core-abilities", "names"]
    assert len(records) == len(domains) == rounds
    for domain in domains:
        assert records[domain] == [
            "spawn",
            "admit_executor",
            "bound",
            "publish",
            "unbound",
            "withdraw_executor",
            "kill",
            "ack_exit",
        ], (domain, records[domain])
    return records
