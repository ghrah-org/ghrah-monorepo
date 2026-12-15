"""装配成员实体、Core 持有快照与按声明创建 Agent 的校验。"""

import sqlite3
from asyncio import run
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.installer import install_package, prepare_archive
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.assembly_members import (
    AssemblyMember,
    MemberAxes,
    MemberError,
    parse_members,
)
from ghrah.agents.management import AgentManagement
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah.persistence.schema import SCHEMA_VERSION
from ghrah_core.agent_management import AgentProvider

_OPERATION = {
    "package": "ghrah.core",
    "member": "ghrah.core.branch_info",
    "type": "operation",
    "version": "0.1.0",
    "axes": {"visible": True, "bind": True},
}
_ALLOW = frozenset({"ability_grant", "ability_bind"})


def _skill_archive(tmp_path: Path) -> Path:
    path = tmp_path / "note.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("SKILL.md", "---\nname: note\ndescription: Note body\n---\n# Note\n")
    return prepare_archive(path, tmp_path / "source", "note.zip")


def _bounds(core, agent_id: str) -> tuple[str, ...]:
    return tuple(tool.name for tool in core.abilities.authorized_tools(agent_id))


def test_member_parsing_rejects_duplicates_and_bad_axes():
    with pytest.raises(MemberError, match="重复"):
        parse_members([_OPERATION, dict(_OPERATION)])
    with pytest.raises(MemberError, match="版本"):
        AssemblyMember.from_wire({**_OPERATION, "version": "1.0"})
    with pytest.raises(MemberError, match="axes"):
        AssemblyMember.from_wire({**_OPERATION, "axes": {"hidden": True}})
    for axes in ({"bind": "false"}, {"visible": 1}, {"bind": 0}, ["bind"]):
        with pytest.raises(MemberError, match="axes"):
            AssemblyMember.from_wire({**_OPERATION, "axes": axes})
    with pytest.raises(MemberError, match="data"):
        AssemblyMember.from_wire({**_OPERATION, "data": ["bad"]})
    with pytest.raises(MemberError, match="绑定别名"):
        AssemblyMember.from_wire({**_OPERATION, "axes": {"bind": False}, "default_binding": "info"})
    with pytest.raises(MemberError, match="重复"):
        parse_members([_OPERATION, {**_OPERATION, "member": "branch_info"}])
    legacy = AssemblyMember.from_wire({**_OPERATION, "axes": {"available": False}})
    assert legacy.axes == MemberAxes(visible=True, bind=False)


def test_assembly_creation_grants_binds_and_persists_snapshot_in_core(tmp_path):
    database = tmp_path / "core.db"
    with (
        open_core(database) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        receipt, created = management.create_assembly(
            "host", request_id="1" * 32, name="装配", members=[_OPERATION]
        )
        agent_id = receipt["agent_id"]
        assert created
        assert _bounds(core, agent_id) == ("branch_info",)
        assert len(receipt["members"]) == 1
        assert receipt["members"][0]["member"] == "ghrah.core.branch_info"
        assert receipt["members"][0]["axes"] == {"visible": True, "bind": True}
        assert receipt["members"][0]["data"]["title"]
        listed, changed = management.members(agent_id=agent_id)
        assert not changed
        assert listed["agent_id"] == agent_id
        assert listed["members"] == [
            {
                **receipt["members"][0],
                "granted": True,
                "bound": True,
                "available": True,
            }
        ]
        replay, again = management.create_assembly(
            "host", request_id="1" * 32, name="装配", members=[_OPERATION]
        )
        assert replay == receipt and not again
        with pytest.raises(CoreError, match="创建编号"):
            management.create_assembly(
                "host",
                request_id="1" * 32,
                name="装配",
                members=[{**_OPERATION, "axes": {"bind": False}}],
            )
        ref = AssemblyMember.from_wire(receipt["members"][0]).ref
        assert core.abilities.revoke(agent_id, ref)
        revoked, _ = management.members(agent_id=agent_id)
        assert revoked["members"][0]["granted"] is False
        assert revoked["members"][0]["bound"] is False
        assert revoked["members"][0]["available"] is True
        replay, again = management.create_assembly(
            "host", request_id="1" * 32, name="装配", members=[_OPERATION]
        )
        assert replay == receipt and not again
        assert _bounds(core, agent_id) == ()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        rows = db.execute("SELECT agent_id, member, binding FROM agent_assembly_members").fetchall()
        assert rows == [(agent_id, "ghrah.core.branch_info", None)]
    with (
        open_core(database) as reopened,
        closing(AbilityLibrary(reopened, None, core_tools)) as library,
    ):
        restored, _ = AgentManagement(reopened, library).members(agent_id=agent_id)
        assert restored["members"][0]["member"] == "ghrah.core.branch_info"
        assert restored["members"][0]["data"]["title"]
        assert restored["members"][0]["granted"] is False


def test_assembly_rejects_unknown_member_without_partial_rows(tmp_path):
    database = tmp_path / "core.db"
    with (
        open_core(database) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        with pytest.raises(CoreError, match="不可用"):
            management.create_assembly(
                "host",
                request_id="2" * 32,
                name="坏",
                members=[{**_OPERATION, "member": "ghrah.core.missing"}],
            )
        assert core.agents.list() == ()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_assembly_members").fetchone() == (0,)


def test_assembly_binding_alias_renames_managed_tool(tmp_path):
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        receipt, _ = management.create_assembly(
            "host",
            request_id="4" * 32,
            name="别名",
            members=[{**_OPERATION, "default_binding": "info"}],
        )
        agent_id = receipt["agent_id"]
        assert _bounds(core, agent_id) == ("info",)
        assert receipt["members"][0]["binding"] == "info"
        state = management.members(agent_id=agent_id)[0]["members"][0]
        assert state["binding"] == "info"
        assert state["granted"] and state["bound"] and state["available"]
        before = core.abilities.binding_snapshot(agent_id)
        renamed, _ = core.abilities.replace_bindings(
            agent_id,
            before["version"],
            (("renamed_info", AssemblyMember.from_wire(receipt["members"][0]).ref),),
        )
        assert renamed["bindings"][0]["name"] == "renamed_info"
        after = management.members(agent_id=agent_id)[0]["members"][0]
        assert after["binding"] == "info" and after["bound"] is True


def test_assembly_skill_without_binding_still_grants(tmp_path):
    root = tmp_path / "installed"
    install_package(root, _skill_archive(tmp_path))
    skill = {
        "package": "note",
        "member": "note.note",
        "type": "skill",
        "version": "0.1.0",
        "axes": {"visible": True, "bind": False},
    }
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, root, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        receipt, _ = management.create_assembly(
            "host", request_id="3" * 32, name="技能", members=[skill]
        )
        agent_id = receipt["agent_id"]
        assert _bounds(core, agent_id) == ()
        assert receipt["members"][0]["data"]["media_type"]
        state = management.members(agent_id=agent_id)[0]["members"][0]
        assert state["granted"] and not state["bound"] and state["available"]


def test_agent_provider_exposes_core_only_member_interface(tmp_path):
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        provider = AgentProvider(core, management, None, None)
        arguments = {
            "request_id": "5" * 32,
            "name": "入口",
            "members": [_OPERATION],
        }
        with pytest.raises(CoreError, match="授予"):
            run(provider.invoke("host", "agent_assembly_create", arguments, permissions=set()))
        with pytest.raises(CoreError, match="绑定"):
            run(
                provider.invoke(
                    "host",
                    "agent_assembly_create",
                    arguments,
                    permissions={"ability_grant"},
                )
            )
        assert core.agents.list() == ()
        with pytest.raises(CoreError, match="布尔"):
            run(
                provider.invoke(
                    "host",
                    "agent_assembly_create",
                    {**arguments, "members": [{**_OPERATION, "axes": {"bind": "false"}}]},
                    permissions=_ALLOW,
                )
            )
        grant_only = run(
            provider.invoke(
                "host",
                "agent_assembly_create",
                {
                    **arguments,
                    "request_id": "6" * 32,
                    "name": "仅授权",
                    "members": [{**_OPERATION, "axes": {"bind": False}}],
                },
                permissions={"ability_grant"},
            )
        )
        bound_only_state = management.members(agent_id=grant_only.value["agent_id"])[0]["members"][
            0
        ]
        assert bound_only_state["granted"] is True and bound_only_state["bound"] is False
        created = run(
            provider.invoke("host", "agent_assembly_create", arguments, permissions=_ALLOW)
        )
        assert created.reported_effect == "EFFECT_OCCURRED"
        agent_id = created.value["agent_id"]
        assert created.value["members"][0]["member"] == "ghrah.core.branch_info"
        listed = run(
            provider.invoke("host", "agent_members", {"agent_id": agent_id}, permissions=set())
        )
        assert listed.reported_effect == "NO_EFFECT"
        assert listed.value == management.members(agent_id=agent_id)[0]
        assert listed.value["members"][0]["granted"] is True
        assert listed.value["members"][0]["bound"] is True
        assert listed.value["members"][0]["available"] is True
        with pytest.raises(CoreError, match="没有可管理"):
            run(
                provider.invoke("other", "agent_members", {"agent_id": agent_id}, permissions=set())
            )
