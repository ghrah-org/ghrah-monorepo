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
from test_core_runtime import ROOT, _core_host, _operator_calls, _send_turn


def _distribution(tmp_path, url):
    actions = [
        "catalog_member",
        "catalog_reload",
        "agent_create",
        "agent_get",
        "agent_start",
        "agent_branch_create",
        "agent_branch_configuration",
        "message_send",
        "message_get",
        "ability_grant",
        "ability_bind",
        "ability_revoke",
        "ability_inspect",
    ]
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
        str(ROOT / "ghrah-core/core-management.toml"),
        str(component),
    ]
    manifest = tmp_path / "distribution.toml"
    manifest.write_text(f"""
schema = 1
version = "test-delegation"
services = ["names", "core-abilities"]
components = {json.dumps(components)}
[ready_dependencies]
core-abilities = ["names"]
[settings.core-abilities]
data_dir = {json.dumps(str(tmp_path / "core"))}
model_url = {json.dumps(url)}
model_name = "test-model"
[settings.core-abilities.executors.metrics]
path = "/scheme/lab/metrics"
contract = "{CONTRACT}"
delegation = {{ namespaces = ["lab"] }}
[settings.metrics]
executor_target = "core-abilities"
[[access]]
subject = "metrics"
resource = "core-abilities"
actions = ["declare_ability", "register_executor"]
[[access]]
subject = "core-abilities"
resource = "metrics"
actions = ["execute"]
[[access]]
subject = "operator"
resource = "core-abilities"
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
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))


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
    distribution = _distribution(tmp_path, url)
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
        branch = {**agent, "branch_id": state["default_branch_id"]}

        async def configuration():
            return await operator.call(agents, "agent_branch_configuration", branch)

        initial = await configuration()
        assert initial["last_claim"] is None
        assert initial["tool_resolution"]["source"] == "agent_default"
        (tool,) = initial["tools"]
        assert tool["name"] == "measure" and tool["declared"] and tool["executor_registered"]
        assert any(row["ref"] == entry["ref"] for row in initial["tool_candidates"])
        sent = await operator.call(
            messages,
            "message_send",
            {
                "client_request_id": "request",
                "targets": [branch],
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
        claim = (await configuration())["last_claim"]
        assert claim["turn_id"] == turn["turn_id"]
        assert claim["declarations"][0]["binding_id"] == tool["binding_id"]
        await manager.stop("metrics")
        async with asyncio.timeout(5):
            while (offline := await configuration())["tools"][0]["executor_registered"]:
                await asyncio.sleep(0.02)
        assert offline["tools"][0]["definition_registered"]
        assert offline["last_claim"] == claim
        await manager.start("metrics")
        await _published(manager)
        assert (await configuration())["tools"] == initial["tools"]
        await operator.call(handle, "ability_revoke", entry)
        revoked = await configuration()
        assert not revoked["tools"]
        assert all(row["ref"] != entry["ref"] for row in revoked["tool_candidates"])
        assert revoked["last_claim"] == claim


async def test_independent_host_declares_after_boot_and_rejoins(tmp_path, model_server):
    url, results = model_server
    ref = asdict(REF)
    distribution = _distribution(tmp_path, url)
    async with _core_host(distribution) as (manager, connect):
        operator = await connect("operator", "peer")
        details, call = await _operator_calls(operator)
        agent = {"agent_id": details["agent_id"]}
        original = manager.runtime_status()["core-abilities"]
        with pytest.raises(RemoteError) as missing:
            await call("catalog_member", ref=ref)
        assert missing.value.code == "NOT_FOUND"
        with pytest.raises(RemoteError) as unknown:
            await call("ability_grant", **agent, ref=ref)
        assert unknown.value.code == "TOOL_UNAVAILABLE"
        with pytest.raises(RemoteError):
            await operator.open("/scheme/ability/default", actions=["declare_ability"])
        first = await manager.start("metrics")
        await _published(manager)
        assert first["pid"] not in (original["pid"], os.getpid())
        assert manager.runtime_status()["core-abilities"]["instance_id"] == original["instance_id"]
        entry = await call("catalog_member", ref=ref)
        assert entry["executable"] and entry["member_source"] == "component"
        with pytest.raises(RemoteError) as denied:
            await call("ability_bind", **agent, ref=ref, name="measure")
        assert denied.value.code == "ABILITY_DENIED"
        await call("ability_grant", **agent, ref=ref)
        await call("ability_bind", **agent, ref=ref, name="measure")
        branch = await call("agent_branch_create", **agent, name="test", request_id="test")

        async def turn(text):
            await _send_turn(call, {**agent, "branch_id": branch["branch_id"]}, text, text=text)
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
        await manager.stop("core-abilities")
        assert manager.runtime_status()["metrics"]["instance_id"] == second["instance_id"]
        await manager.start("core-abilities")
        restored, call = await _operator_calls(operator)
        assert restored["agent_id"] == details["agent_id"]
        assert restored["branch_id"] == details["branch_id"]
        assert restored["agent_instance_id"] != details["agent_instance_id"]
        assert await _published(manager) != old_domain
        await call("catalog_reload")
        assert await turn("restart") == {"length": 7, "pid": second["pid"]}
