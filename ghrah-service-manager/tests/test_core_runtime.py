import asyncio
import hashlib
import json
import os
import secrets
import signal
import sqlite3
from contextlib import closing
from dataclasses import asdict
from multiprocessing import Pipe
from pathlib import Path

import pytest
from aiohttp import web
from core_executor_fixture import CONTRACT, REF
from fixture_manifest import load_manifest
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
  "open_session", "grant_tool", "bind_tool", "run_turn", "read_turn",
  "tool_configuration", "register_executor",
]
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
                alias = "session_info" if prompt == "会话信息" else "echo"
                arguments = {} if alias == "session_info" else {"text": prompt}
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


async def _exercise(distribution, tmp_path, requests, replies):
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
        original_core = manager.runtime_status()["core-runtime"]
        assert {
            name for name, item in manager.runtime_status().items() if item["phase"] == "ready"
        } == {"names", "core-runtime"}
        operator = await connect("operator", "peer")
        handle = await operator.open("/scheme/core/runtime")
        registry = await operator.open("/scheme/core/executors")
        with pytest.raises(RemoteError) as denied:
            await operator.call(
                registry, "register_executor", {"contract": CONTRACT, "refs": [asdict(REF)]}
            )
        assert denied.value.code == "ACCESS_DENIED"

        async def call(action, **args):
            return await operator.call(handle, action, args)

        async def session(name):
            return (await call("open_session", name=name, request_id=name))["session_id"]

        async def turn(session_id, request_id, text):
            args = dict(session_id=session_id, request_id=request_id, text=text)
            result = await call("run_turn", **args)
            assert result["delivery"]["state"] == "completed", result
            assert result["message"]["room"] is None
            assert await call("read_turn", turn_id=result["turn_id"]) == result
            return result

        plain = await session("plain")
        assert (await turn(plain, "plain-1", "文本一"))["reply"]["text"] == "收到：文本一"
        assert requests["文本一"] == []
        with pytest.raises(RemoteError) as missing:
            await call(
                "grant_tool", ref={"package": "ghrah.fs", "version": "0.1.0", "member": "read_file"}
            )
        assert missing.value.code == "ABILITY_MEMBER_NOT_FOUND"
        for ref in (
            asdict(REF),
            {"package": "ghrah.core", "version": "0.1.0", "member": "session_info"},
        ):
            await call("grant_tool", ref=ref)
            await call("bind_tool", ref=ref, name=ref["member"])
        tools = await session("tools")
        await turn(tools, "session-info", "会话信息")
        assert replies["会话信息"]["agent"]["session_id"] == tools
        await turn(tools, "before-start", "启动前")
        assert replies["启动前"] == {"error": "TOOL_UNAVAILABLE"}

        first = await manager.start("echo-executor")
        assert first["pid"] not in (original_core["pid"], os.getpid())
        online = await turn(tools, "online", "在线")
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
            for row in (await call("tool_configuration", session_id=tools))["tools"]
            if row["name"] == "echo"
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
        assert requests["文本二"] == []
        with closing(sqlite3.connect(tmp_path / "core" / "core.sqlite3")) as db:
            rows = db.execute(
                "SELECT result FROM managed_tool_calls WHERE turn_id = ?", (rejoined["turn_id"],)
            ).fetchall()
        assert [json.loads(row[0]) for row in rows] == [replies["重连后"]]
    finally:
        if watch is not None:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
        if manager is not None:
            await manager.shutdown()
        await kernel.aclose()
        await asyncio.gather(*(client.aclose() for client in clients))
    assert kernel.report()["stats"]["domains_live"] == 0
