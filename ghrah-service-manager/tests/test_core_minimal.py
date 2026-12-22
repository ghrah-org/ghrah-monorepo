"""最小组合按发行版的授权和依赖启动，不需要项目或界面。"""

import tomllib

import pytest
from fixture_manifest import _providers
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.core import open_core
from ghrah.minimal_agent import SCHEMES
from ghrah_kernel.client import RemoteError
from ghrah_service_manager.manifest import _assemble_manifest, _python_caller_modes
from test_core_runtime import ROOT, _core_host


def _distribution(tmp_path):
    # 使用源码环境加载与发布代相同的服务、生命周期和动作许可。
    path = ROOT / "examples/core-minimal/distribution.toml"
    release = tomllib.loads(path.read_text())
    component = path.parent / release["components"]["ghrah-core"]["manifest"]
    artifacts = tomllib.loads(component.read_text())["artifacts"]
    assert "core-runtime" not in artifacts
    providers = _providers(path, [str(ROOT / "ghrah-kernel/component.toml")])
    for key in ("core-abilities", "minimal-agent"):
        service = release["services"][key]
        definition = tomllib.loads((ROOT / artifacts[service["definition"]]["path"]).read_text())
        providers[key] = {
            "launch": {"module": definition["entry"]["module"]},
            "provider": definition["provider"],
            "kind": definition["service_kind"],
            "schemes": definition["schemes"],
            "requires_ready": list(service.get("dependencies", {}).values()),
            "bindings": {
                name: {**binding, "scope": "system", "namespace": "system"}
                for name, binding in service.get("bindings", {}).items()
            },
        }
    assert providers["minimal-agent"]["schemes"] == {
        spec["name"]: {"contract": spec["contract"], "actions": spec["actions"]} for spec in SCHEMES
    }
    for mapping in release["projections"]["core-abilities"].values():
        assert mapping["path"] not in {"core", "abilities"}
        release["settings"]["core-abilities"][mapping["to"].removeprefix("/")] = str(
            tmp_path / mapping["path"]
        )
    raw = {
        "version": release["version"],
        "services": release["boot"]["enabled"],
        "settings": release["settings"],
        "access": [{k: v for k, v in rule.items() if k != "reason"} for rule in release["access"]],
    }
    return _assemble_manifest(path, raw, providers, _python_caller_modes(raw, providers), None)


async def test_minimal_agent_replays_creation_and_preserves_owner_and_configuration(tmp_path):
    distribution = _distribution(tmp_path)
    database = tmp_path / "managed-core/core.sqlite3"
    database.parent.mkdir()
    with open_core(database, templates=(AgentTemplate("other"),)) as core:
        foreign = core.agents.create("另一个 Agent", "other").agent_id
    async with _core_host(distribution) as (manager, connect):
        assert set(manager.runtime_status()) == {"names", "core-abilities", "minimal-agent"}
        first = manager.runtime_status()["minimal-agent"]["details"]
        agent = first["agent_id"]
        assert agent != foreign
        caller = await connect("minimal-agent", "peer")
        handle = await caller.open("/scheme/agent/default")
        status = await caller.call(handle, "agent_get", {"agent_id": agent})
        assert status["instance_id"] == first["agent_instance_id"]
        assert status["default_branch_id"] == first["branch_id"] and status["turn_slots"] == 1
        with pytest.raises(RemoteError):
            await caller.open("/scheme/message/default", actions=["message_send"])
        await manager.stop("minimal-agent")
        await manager.start("minimal-agent")
        assert manager.runtime_status()["minimal-agent"]["details"] == first

    conversation = ToolRef("ghrah.core", "0.1.0", "conversation")
    with open_core(database) as core:
        assert core.abilities.revoke(agent, conversation)
        core.agents.update_config(
            agent, expected_revision=0, model_endpoint=None, system_prompt="保留这次修改"
        )
    async with _core_host(distribution) as (manager, _):
        second = manager.runtime_status()["minimal-agent"]["details"]
        assert second["agent_id"] == agent and second["branch_id"] == first["branch_id"]
        assert second["agent_instance_id"] != first["agent_instance_id"]
    with open_core(database) as core:
        assert {item.agent_id for item in core.agents.list()} == {foreign, agent}
        assert core.agents.get(agent).system_prompt == "保留这次修改"
        assert not core.abilities.explain(agent, conversation).allowed
