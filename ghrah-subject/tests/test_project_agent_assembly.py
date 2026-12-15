"""验证 Subject 经 Core Scheme 装配成员并只保存项目归属。"""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, cast

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.assembly_members import AssemblyMember
from ghrah.agents.management import AgentManagement
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.agent_management import AgentProvider
from ghrah_core.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.project_agent_assembly import ASSEMBLY_CREATE, MEMBERS
from ghrah_subject.project_agents import ProjectAgents
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database

_OPERATION = {
    "package": "ghrah.core",
    "member": "ghrah.core.branch_info",
    "type": "operation",
    "version": "0.1.0",
    "axes": {"visible": True, "bind": True},
}
_ALLOW = frozenset({"ability_grant", "ability_bind"})


class LocalAgentScheme:
    """模拟 Kernel 调用者，把每次 Scheme 调用交给真实 Core Provider。"""

    def __init__(self, provider: AgentProvider, permissions=_ALLOW) -> None:
        self._provider, self.permissions, self.trace = provider, permissions, []

    async def open(self, path: str, *, actions):
        assert path == "/scheme/agent/default"
        self.trace.append(("open", tuple(actions)))
        return actions[0]

    async def call(self, handle: str, action: str, arguments: dict) -> dict:
        assert handle == action
        self.trace.append(("call", action))
        try:
            result = await self._provider.invoke(
                SUBJECT_PRINCIPAL, action, arguments, permissions=self.permissions
            )
        except CoreError as exc:
            raise RemoteError(ErrorRecord(exc.code, str(exc))) from exc
        return result.value

    async def close(self, handle: str) -> None:
        assert handle in ("agent_assembly_create", "agent_members")
        self.trace.append(("close", handle))


def _agents(store: AgentStore, caller: Any) -> ProjectAgents:
    return ProjectAgents(
        store,
        cast(Any, None),
        caller,
        "/scheme/agent/default",
        cast(Any, None),
        cast(Any, None),
    )


async def test_assembly_and_live_members_travel_through_core_scheme(tmp_path: Path):
    with (
        open_database(tmp_path / "subject.db") as db,
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        provider = AgentProvider(core, AgentManagement(core, library), None, None)
        scheme = LocalAgentScheme(provider)
        agents = _agents(AgentStore(db), scheme)
        handlers = agents.handlers()
        project = (
            Projects(db).create("admin", request_id="project", name="项目").value["project_id"]
        )
        request = dict(
            request_id="assembly-1",
            project_id=project,
            name="研究助手",
            description="按成员装配",
            members=[dict(_OPERATION)],
        )

        created = await handlers[ASSEMBLY_CREATE]("admin", **request)
        agent_id = created.value["agent_id"]
        assert created.changed
        assert created.value["name"] == "研究助手"
        assert created.value["template_id"] is None
        assert created.value["template_revision"] is None
        assert "members" not in created.value
        assert scheme.trace == [
            ("open", ("agent_assembly_create",)),
            ("call", "agent_assembly_create"),
            ("close", "agent_assembly_create"),
        ]
        with closing(sqlite3.connect(tmp_path / "subject.db")) as check:
            columns = {row[1] for row in check.execute("PRAGMA table_info(project_agents)")}
            assert columns.isdisjoint({"members", "member", "granted", "bound", "available"})
            stored = check.execute(
                "SELECT template_id, template_revision FROM project_agents WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            assert stored == (None, None)

        scheme.trace.clear()
        listed = await handlers[MEMBERS](project_id=project, agent_id=agent_id)
        assert listed["agent_id"] == agent_id
        assert len(listed["members"]) == 1
        member = listed["members"][0]
        assert member["member"] == _OPERATION["member"]
        assert member["type"] == _OPERATION["type"]
        assert member["version"] == _OPERATION["version"]
        assert member["axes"] == _OPERATION["axes"]
        assert member["granted"] is True
        assert member["bound"] is True
        assert member["available"] is True
        assert scheme.trace == [
            ("open", ("agent_members",)),
            ("call", "agent_members"),
            ("close", "agent_members"),
        ]

        scheme.trace.clear()
        replay = await handlers[ASSEMBLY_CREATE]("admin", **request)
        assert not replay.changed
        assert replay.value["agent_id"] == agent_id
        assert scheme.trace == []

        plain = {
            key: member[key] for key in ("member", "namespace", "name", "type", "version", "axes")
        }
        ref = AssemblyMember.from_wire(plain).ref
        assert core.abilities.revoke(agent_id, ref)
        revoked = await handlers[MEMBERS](project_id=project, agent_id=agent_id)
        assert revoked["members"][0]["granted"] is False
        assert revoked["members"][0]["bound"] is False
        assert revoked["members"][0]["available"] is True
        assert len(scheme.trace) == 3


async def test_assembly_without_members_succeeds_and_reports_empty_snapshot(tmp_path: Path):
    with (
        open_database(tmp_path / "subject.db") as db,
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        provider = AgentProvider(core, AgentManagement(core, library), None, None)
        scheme = LocalAgentScheme(provider, permissions=set())
        handlers = _agents(AgentStore(db), scheme).handlers()
        project = (
            Projects(db).create("admin", request_id="project", name="项目").value["project_id"]
        )
        created = await handlers[ASSEMBLY_CREATE](
            "admin",
            request_id="empty-assembly",
            project_id=project,
            name="空白助手",
            members=[],
        )
        agent_id = created.value["agent_id"]
        assert created.changed
        assert core.abilities.authorized_tools(agent_id) == ()
        assert scheme.trace == [
            ("open", ("agent_assembly_create",)),
            ("call", "agent_assembly_create"),
            ("close", "agent_assembly_create"),
        ]
        listed = await handlers[MEMBERS](project_id=project, agent_id=agent_id)
        assert listed == {"agent_id": agent_id, "members": []}
        replay = await handlers[ASSEMBLY_CREATE](
            "admin",
            request_id="empty-assembly",
            project_id=project,
            name="空白助手",
            members=[],
        )
        assert not replay.changed and replay.value["agent_id"] == agent_id


async def test_member_errors_and_missing_permissions_return_core_codes(tmp_path: Path):
    with (
        open_database(tmp_path / "subject.db") as db,
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        provider = AgentProvider(core, AgentManagement(core, library), None, None)
        scheme = LocalAgentScheme(provider)
        agents = _agents(AgentStore(db), scheme)
        create = agents.handlers()[ASSEMBLY_CREATE]
        project = (
            Projects(db).create("admin", request_id="project", name="项目").value["project_id"]
        )
        with pytest.raises(SubjectError) as missing:
            await create(
                "admin",
                request_id="missing",
                project_id=project,
                name="缺少成员",
                members=[{**_OPERATION, "member": "ghrah.core.not_installed"}],
            )
        assert missing.value.code == "ABILITY_UNAVAILABLE"
        assert scheme.trace[-1] == ("close", "agent_assembly_create")
        scheme.trace.clear()
        scheme.permissions = set()
        with pytest.raises(SubjectError) as denied:
            await create(
                "admin",
                request_id="denied",
                project_id=project,
                name="无授予权限",
                members=[dict(_OPERATION)],
            )
        assert denied.value.code == "ACCESS_DENIED"
        assert scheme.trace[-1] == ("close", "agent_assembly_create")


class StubAgentScheme:
    """按 Core 的已执行或未确认语义返回装配回执。"""

    def __init__(self) -> None:
        self.arguments: list[dict] = []

    async def open(self, path: str, *, actions):
        assert path == "/scheme/agent/default"
        return actions[0]

    async def call(self, handle: str, action: str, arguments: dict) -> dict:
        assert handle == action
        self.arguments.append(arguments)
        if len(self.arguments) == 1:
            return {"agent_id": "wrong", "request_id": "other"}
        return {"agent_id": "b" * 32, "request_id": arguments["request_id"]}

    async def close(self, handle: str) -> None:
        assert handle == "agent_assembly_create"


async def test_unconfirmed_assembly_reuses_request_id_for_idempotent_recovery(tmp_path: Path):
    with open_database(tmp_path / "subject.db") as db:
        scheme = StubAgentScheme()
        agents = _agents(AgentStore(db), scheme)
        create = agents.handlers()[ASSEMBLY_CREATE]
        project = (
            Projects(db).create("admin", request_id="project", name="项目").value["project_id"]
        )
        request = dict(
            request_id="assembly-retry",
            project_id=project,
            name="待核对",
            members=[dict(_OPERATION)],
        )
        with pytest.raises(ProviderFault) as pending:
            await create("admin", **request)
        assert pending.value.code == "CREATION_PENDING"
        recovered = await create("admin", **request)
        assert recovered.changed
        assert recovered.value["agent_id"] == "b" * 32
        assert [arguments["request_id"] for arguments in scheme.arguments[0:2]] == [
            scheme.arguments[0]["request_id"],
            scheme.arguments[0]["request_id"],
        ]
        replayed = await create("admin", **request)
        assert not replayed.changed
        assert replayed.value["agent_id"] == "b" * 32
        assert len(scheme.arguments) == 2
