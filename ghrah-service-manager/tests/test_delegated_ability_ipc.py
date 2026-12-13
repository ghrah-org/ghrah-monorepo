"""Core 启动后，独立服务动态登记先前未知的定义和实现。"""

import asyncio
import json
import os
from dataclasses import asdict
from pathlib import Path

import pytest
from aiohttp import web
from fixture_manifest import load_manifest
from ghrah_kernel.client import RemoteError
from metrics_host_fixture import CONTRACT, REF
from test_core_runtime import ROOT, _core_host, _operator_calls


def _distribution(tmp_path, url, *, project=False):
    core = "core-abilities" if project else "core-runtime"
    component_name = "core-management.toml" if project else "component.toml"
    actions = ["catalog_member", "catalog_reload"]
    if project:
        actions.extend(
            [
                "agent_create",
                "agent_get",
                "agent_start",
                "message_send",
                "message_get",
                "ability_grant",
                "ability_bind",
                "ability_inspect",
            ]
        )
    else:
        actions.extend(["open_branch", "grant_tool", "bind_tool", "run_turn"])
    component = tmp_path / "metrics.toml"
    component.write_text(f"""
schema = 1
id = "metrics"
version = "1.0.0"
[build]
[providers.metrics]
module = "metrics_host_fixture"
provider = "executor"
kind = "executor"
requires_ready = ["names"]
[providers.metrics.schemes.metrics]
contract = "{CONTRACT}"
actions = ["execute"]
[providers.metrics.schemes.lifecycle]
contract = "ghrah.service-lifecycle/v1"
actions = ["publish_executor"]
[providers.metrics.bindings.metrics]
path = "/scheme/lab/metrics"
scheme = "metrics"
scope = "system"
namespace = "system"
[providers.operator]
module = "metrics_host_fixture"
provider = "operator"
kind = "operator"
[providers.operator.schemes.metrics]
contract = "{CONTRACT}"
actions = ["execute"]
""")
    components = [
        str(ROOT / "ghrah-kernel/component.toml"),
        str(ROOT / "ghrah-core" / component_name),
        str(component),
    ]
    manifest = tmp_path / "distribution.toml"
    manifest.write_text(f"""
schema = 1
version = "test-delegation"
services = ["names", "{core}"]
components = {json.dumps(components)}
[ready_dependencies]
{core} = ["names"]
[settings.{core}]
data_dir = {json.dumps(str(tmp_path / "core"))}
model_url = {json.dumps(url)}
model_name = "test-model"
[settings.{core}.executors.metrics]
path = "/scheme/lab/metrics"
contract = "{CONTRACT}"
delegation = {{ namespaces = ["lab"] }}
[settings.metrics]
executor_target = "{core}"
[[access]]
subject = "metrics"
resource = "{core}"
actions = ["declare_ability", "register_executor"]
[[access]]
subject = "{core}"
resource = "metrics"
actions = ["execute"]
[[access]]
subject = "operator"
resource = "{core}"
actions = {json.dumps(actions)}
""")
    return load_manifest(manifest)


async def _published(manager):
    async with asyncio.timeout(6):
        while True:
            status = manager.runtime_status()["metrics"]["executor_publication"]
            assert status["phase"] != "failed", status
            if status["phase"] == "published":
                return status["domain_id"]
            await asyncio.sleep(0.02)


@pytest.fixture(autouse=True)
def _module_path(monkeypatch):
    paths = [str(Path(__file__).parent), *[str(path) for path in ROOT.glob("ghrah-*/src")]]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))


@pytest.fixture
async def model_server():
    results = {}

    async def model(request):
        body = await request.json()
        messages = body["messages"]
        text = next(msg["content"] for msg in reversed(messages) if msg["role"] == "user")
        if messages[-1]["role"] == "tool":
            results[text] = json.loads(messages[-1]["content"])
            message = {"content": "完成"}
        else:
            assert [tool["function"]["name"] for tool in body["tools"]] == ["measure"]
            message = {
                "tool_calls": [
                    {
                        "type": "function",
                        "id": text,
                        "function": {"name": "measure", "arguments": json.dumps({"text": text})},
                    }
                ]
            }
        return web.json_response({"choices": [{"message": message}]})

    app = web.Application()
    app.router.add_post("/chat", model)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{server.addresses[0][1]}/chat", results
    finally:
        await server.cleanup()


async def test_project_core_admits_external_service(tmp_path, model_server):
    url, results = model_server
    distribution = _distribution(tmp_path, url, project=True)
    async with _core_host(distribution) as (manager, connect):
        operator = await connect("operator", "peer")
        handle = await operator.open("/scheme/ability/default")
        agents = await operator.open("/scheme/agent/default")
        messages = await operator.open("/scheme/message/default")
        created = await operator.call(
            agents,
            "agent_create",
            {
                "name": "worker",
                "request_id": "new",
                "model_endpoint": "test-model",
                "max_iterations": 3,
                "abilities": [
                    {
                        "package": "ghrah.core",
                        "version": "0.1.0",
                        "member": "conversation",
                        "kind": "operation",
                    }
                ],
            },
        )
        agent = {"agent_id": created["agent_id"]}
        state = await operator.call(agents, "agent_get", agent)
        await operator.call(
            agents,
            "agent_start",
            {
                **agent,
                "instance_id": "running",
                "expected_revision": 0,
            },
        )
        service = await manager.start("metrics")
        await _published(manager)
        with pytest.raises(RemoteError):
            await operator.open("/scheme/ability/default", actions=["ability_host_configure"])
        entry = {**agent, "ref": asdict(REF)}
        result = await operator.call(handle, "ability_inspect", entry)
        assert result["executable"] and result["member_source"] == "component"
        assert not result["allowed"] and not result["bindings"]
        await operator.call(handle, "ability_grant", entry)
        await operator.call(handle, "ability_bind", {**entry, "name": "measure"})
        sent = await operator.call(
            messages,
            "message_send",
            {
                "client_request_id": "request",
                "targets": [{**agent, "branch_id": state["default_branch_id"]}],
                "blocks": [{"type": "text", "text": "running"}],
            },
        )
        async with asyncio.timeout(10):
            while True:
                response = await operator.call(
                    messages, "message_get", {"message_id": sent["message_id"]}
                )
                turn = response.get("turn") or response["delivery"]
                if turn["state"] in ("completed", "aborted", "failed"):
                    break
                await asyncio.sleep(0.02)
        assert turn["state"] == "completed", turn
        assert results["running"] == {"length": 7, "pid": service["pid"]}


async def test_independent_host_declares_after_boot_and_rejoins(tmp_path, model_server):
    url, results = model_server
    ref = asdict(REF)
    distribution = _distribution(tmp_path, url)
    async with _core_host(distribution) as (manager, connect):
        operator = await connect("operator", "peer")
        call = await _operator_calls(manager, operator)
        original = manager.runtime_status()["core-runtime"]
        with pytest.raises(RemoteError) as missing:
            await call("catalog_member", ref=ref)
        assert missing.value.code == "NOT_FOUND"
        with pytest.raises(RemoteError) as unknown:
            await call("grant_tool", ref=ref)
        assert unknown.value.code == "ABILITY_MEMBER_NOT_FOUND"
        with pytest.raises(RemoteError):
            await operator.open("/scheme/ability/default", actions=["declare_ability"])
        first = await manager.start("metrics")
        await _published(manager)
        assert first["pid"] not in (original["pid"], os.getpid())
        assert manager.runtime_status()["core-runtime"]["instance_id"] == original["instance_id"]
        entry = await call("catalog_member", ref=ref)
        assert entry["executable"] and entry["member_source"] == "component"
        with pytest.raises(RemoteError) as denied:
            await call("bind_tool", ref=ref, name="measure")
        assert denied.value.code == "ABILITY_DENIED"
        await call("grant_tool", ref=ref)
        await call("bind_tool", ref=ref, name="measure")
        branch = await call("open_branch", name="test", request_id="test")

        async def turn(text):
            result = await call(
                "run_turn", branch_id=branch["branch_id"], request_id=text, text=text
            )
            assert result["delivery"]["state"] == "completed", result
            return results[text]

        assert await turn("live") == {"length": 4, "pid": first["pid"]}
        await manager.stop("metrics")
        async with asyncio.timeout(5):
            while (await call("catalog_member", ref=ref))["executable"]:
                await asyncio.sleep(0.02)
        assert await turn("offline") == {"error": "TOOL_UNAVAILABLE"}
        second = await manager.start("metrics")
        old_domain = await _published(manager)
        assert second["instance_id"] != first["instance_id"]
        assert await turn("again") == {"length": 5, "pid": second["pid"]}
        await manager.stop("core-runtime")
        assert manager.runtime_status()["metrics"]["instance_id"] == second["instance_id"]
        await manager.start("core-runtime")
        call = await _operator_calls(manager, operator)
        assert await _published(manager) != old_domain
        await call("catalog_reload")
        assert await turn("restart") == {"length": 7, "pid": second["pid"]}
