import asyncio
import json
from contextlib import closing
from unittest.mock import patch

import pytest
from ghrah.ability_management.ability_api import AbilityApi
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.service.instance_store import write_instance_members
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from ghrah.project_runtime.agent_manager import AgentManager


def test_instance_member_pool_uses_catalog_names_and_runtime_refs(tmp_path):
    request = {
        "name": "成员池助手",
        "request_id": "3" * 32,
        "abilities": [
            {
                "package": "ghrah.core",
                "version": "0.1.0",
                "member": "branch_info",
                "kind": "operation",
            }
        ],
    }
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        receipt, _ = AgentManagement(core, library).create("host", **request)
        agent_id = receipt["agent_id"]
        api = AbilityApi(core, library)
        listed = api.list_instance_members(agent_id=agent_id)
        assert listed.value["items"]
        item = listed.value["items"][0]
        assert item["ref"] == {
            "package": "ghrah.core",
            "version": "0.1.0",
            "member": "ghrah.core.branch_info",
        }
        assert item["bind"] is True
        assert item["available"] is True
        assert item["problem"] is None
        assert "0.1.0" in item["versions"]
        stored = json.loads(
            core.agents._db.execute(
                "SELECT members FROM agent_instances WHERE agent_id = ?", (agent_id,)
            ).fetchone()[0]
        )
        assert stored[0]["member"] == "ghrah.core.branch_info"

        api.set_member_bound(agent_id=agent_id, ref=item["ref"], bind=False)
        unbound = api.list_instance_members(agent_id=agent_id).value["items"][0]
        assert unbound["ref"] == item["ref"]
        assert unbound["bind"] is False
        assert core.abilities.binding_snapshot(agent_id)["bindings"] == []

        api.set_member_bound(agent_id=agent_id, ref=item["ref"], bind=True)
        rebound = api.list_instance_members(agent_id=agent_id).value["items"][0]
        assert rebound["bind"] is True
        assert [row["name"] for row in core.abilities.binding_snapshot(agent_id)["bindings"]] == [
            "branch_info"
        ]

        handlers = AgentManager(core, api, None).handlers()
        handlers["project_agent_ability_revoke"](agent_id=agent_id, ref=item["ref"])
        revoked = api.list_instance_members(agent_id=agent_id).value["items"][0]
        assert revoked["bind"] is False
        assert core.abilities.binding_snapshot(agent_id)["bindings"] == []

        handlers["project_agent_ability_grant"](agent_id=agent_id, ref=item["ref"])
        granted = api.list_instance_members(agent_id=agent_id).value["items"][0]
        assert granted["bind"] is True
        assert [row["name"] for row in core.abilities.binding_snapshot(agent_id)["bindings"]] == [
            "branch_info"
        ]


def test_missing_bound_implementation_is_reported_everywhere(tmp_path):
    request = {
        "name": "缺失实现助手",
        "request_id": "4" * 32,
        "abilities": [
            {
                "package": "ghrah.core",
                "version": "0.1.0",
                "member": "branch_info",
                "kind": "operation",
            }
        ],
    }
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        receipt, _ = AgentManagement(core, library).create("host", **request)
        agent_id = receipt["agent_id"]
        api = AbilityApi(core, library)
        from ghrah.builtin_abilities.core_host import CORE_PRINCIPAL

        registry = core.abilities.registry
        assert registry.withdraw(registry.admitted(CORE_PRINCIPAL))
        item = api.list_instance_members(agent_id=agent_id).value["items"][0]
        assert item["bind"] is True
        assert item["available"] is False
        assert item["problem"] == "可执行实现未装配"
        run = core.agents.attach_run(agent_id, "missing-member-run")
        ref = ToolRef("ghrah.core", "0.1.0", "branch_info")
        with pytest.raises(CoreError, match="可执行实现未装配"):
            core.abilities.tools(run)
        with pytest.raises(CoreError) as raised:
            asyncio.run(core.abilities.execute_granted(run, ref, {}))
        assert raised.value.code == "BOUND_MEMBER_MISSING"
        assert "ghrah.core@0.1.0/ghrah.core.branch_info（可执行实现未装配）" in str(raised.value)


def test_pool_edits_preserve_branch_only_aliases_and_revocation_invalidates_identity(tmp_path):
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        api = AbilityApi(core, library)
        receipt, _ = AgentManagement(core, library).create(
            "host", name="分支助手", request_id="pool"
        )
        agent = receipt["agent_id"]
        ref = ToolRef("ghrah.core", "0.1.0", "branch_info")
        info = {"package": ref.package, "version": ref.version, "member": ref.member}
        api.set_member_bound(agent_id=agent, ref=info, bind=True)
        alias = core.abilities.bind(agent, "details", ref)
        with transaction(core.agents._db):
            assert core.abilities.clear_default(agent, "details", ref)
        api.set_member_bound(agent_id=agent, ref={**info, "member": "conversation"}, bind=True)
        current = {t.name: t for t in core.abilities.authorized_tools(agent)}
        assert current["details"].binding_id == alias.binding_id
        assert [b["name"] for b in core.abilities.binding_snapshot(agent)["bindings"]] == [
            "branch_info"
        ]
        api.set_member_bound(agent_id=agent, ref=info, bind=False)
        api.set_member_bound(agent_id=agent, ref=info, bind=True)
        (rebound,) = core.abilities.authorized_tools(agent)
        assert rebound.name == "branch_info"
        assert rebound.binding_id != current["branch_info"].binding_id


@pytest.mark.parametrize("enabled", [True, False])
def test_project_list_uses_saved_aliases_when_implementation_is_absent(tmp_path, enabled):
    path = tmp_path / "core.db"
    refs = [
        ToolRef("ghrah.core", "0.1.0", name)
        for name in ("search_tools", "describe_tool", "load_skill")
    ]
    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)) as library:
        result, _ = AgentManagement(core, library).create("host", request_id="a" * 32, name="成员")
        agent = result["agent_id"]
        for ref in refs:
            core.abilities.grant(agent, ref)
            core.abilities.bind(agent, "custom_" + ref.member, ref)
    with (
        open_core(path) as core,
        closing(
            AbilityLibrary(
                core, None, core_tools, builtin_packages=None if enabled else frozenset()
            )
        ) as library,
    ):
        api = AbilityApi(core, library)
        query = AgentManager(core, api, None).handlers()["project_agent_ability_list"]
        with patch.object(
            core.abilities, "_raw_members", wraps=core.abilities._raw_members
        ) as reads:
            items = query(agent_id=agent).value["items"]
        assert {row["ref"]["member"]: row["bindings"] for row in items} == {
            "ghrah.core." + ref.member: ["custom_" + ref.member] for ref in refs
        }
        reads.assert_called_once_with(agent)
        if not enabled:
            assert not any(row["available"] for row in items)
            assert not any(core.abilities.executable(ref) for ref in refs)


@pytest.mark.parametrize("size", [0, 300])
def test_member_pool_size_does_not_multiply_snapshot_reads(tmp_path, size):
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        result, _ = AgentManagement(core, library).create("host", request_id="b" * 32, name="目录")
        agent = result["agent_id"]
        members = [
            {
                "namespace": "demo",
                "name": "tools",
                "type": "operation",
                "ability_type": "external",
                "member": f"demo.tools.tool_{i}",
                "version": "0.1.0",
                "data": {},
                "axes": {
                    "visible": True,
                    "bind": True,
                    "tools": {f"alias_{i}": {"id": f"{i:032x}", "default": True}},
                },
            }
            for i in range(size)
        ]
        with transaction(core.agents._db) as db:
            write_instance_members(db, agent, members)
        state = library.state(ToolRef("ghrah.core", "0.1.0", "branch_info"))
        assert state is not None
        with (
            patch.object(
                library,
                "state",
                side_effect=lambda ref: state if int(ref.member.split("_")[-1]) % 2 == 0 else None,
            ),
            patch.object(
                core.abilities, "_raw_members", wraps=core.abilities._raw_members
            ) as reads,
        ):
            items = AbilityApi(core, library).list_instance_members(agent_id=agent).value["items"]
        reads.assert_called_once_with(agent)
        assert [row["bindings"] for row in items] == [[f"alias_{i}"] for i in range(size)]
        assert core.abilities.instance_member_snapshot(agent) == members
