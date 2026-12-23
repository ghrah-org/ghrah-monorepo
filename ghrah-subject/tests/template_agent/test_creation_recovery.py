"""双库恢复、后台扫描、公平性、查证契约和停机。"""

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, call

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.core import open_core
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.protocol import ErrorRecord
from ghrah_subject.adapters.kernel.core_agents import KernelCoreAgents
from ghrah_subject.bootstrap.composition import creation_registry, project_agents
from ghrah_subject.bootstrap.lifecycle import recover_creations
from ghrah_subject.entity import ProjectAgentCreateInputDTO
from ghrah_subject.entity.common import CallContext, StorageError
from ghrah_subject.entity.creation import CommittedCreation, CreationError
from ghrah_subject.projects import Projects
from ghrah_subject.serialization import encode
from ghrah_subject.service.project_agents.creation import AgentCreation
from ghrah_subject.service.project_agents.recovery import CreationRecovery
from ghrah_subject.storage import open_database
from template_fixture import TemplateFixture

CTX = CallContext("owner", "/browser", None, None)
LOOKUP = "agent_creation_get"
NO_EFFECT = "PROVIDER_REPORTED_NO_EFFECT"


def counts(db, core):
    return (
        db.execute("SELECT count(*) FROM agent_creations").fetchone()[0],
        core.agents._db.execute("SELECT count(*) FROM agent_creations").fetchone()[0],
        db.execute("SELECT count(*) FROM project_agents").fetchone()[0],
    )


def caller_for(value):
    caller = AsyncMock()
    caller.open.return_value = "handle"
    caller.invoke.return_value = "invocation"
    caller.wait.return_value = CallResult(
        "invocation", "COMPLETED", "DISPATCHED", NO_EFFECT, value, None
    )
    return caller


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"state": "absent", "agent_id": "a" * 32},
        {"state": "absent", "private": "data"},
        {"state": "committed"},
        {"state": "absent", "request_id": "another"},
        {"state": "committed", "agent_id": "a" * 32, "retirement_state": "live", "input": {}},
        {"state": "committed", "agent_id": "bad", "retirement_state": "live"},
        {"state": "committed", "agent_id": "a" * 32, "retirement_state": "unknown"},
    ],
)
async def test_invalid_evidence_never_becomes_absence_or_dispatch(creation, bad):
    db, request = creation
    registry = creation_registry(db)
    intent = registry.accept("owner", request).intent
    key = intent.payload.request_id
    caller = caller_for({"request_id": key, **bad} if bad is not None else None)
    core = KernelCoreAgents(caller, "core")
    recovery = CreationRecovery(registry, core)
    service = AgentCreation(registry, core, recovery)
    with pytest.raises(CreationError) as pending:
        await service.create(CTX, request)
    assert pending.value.code == "CREATION_PENDING" and pending.value.effect == "NO_EFFECT"
    caller.invoke.assert_awaited_once_with("handle", LOOKUP, {"request_id": key}, timeout_ms=2000)
    assert caller.close.await_args_list == [call("invocation"), call("handle")]
    assert registry.store.load_pending(key) == intent


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ("ACCESS_DENIED", "LOOKUP_DENIED"),
        ("REVOKED", "LOOKUP_DENIED"),
        ("UNKNOWN_ACTION", "LOOKUP_UNSUPPORTED"),
        ("WAIT_TIMEOUT", "LOOKUP_UNAVAILABLE"),
        ("STORAGE_UNAVAILABLE", "LOOKUP_STORAGE"),
        ("disconnect", "LOOKUP_UNAVAILABLE"),
        ("wrong_effect", "LOOKUP_INVALID"),
        ("expired", "LOOKUP_UNAVAILABLE"),
    ],
)
async def test_lookup_failures_remain_distinct(creation, error, code):
    db, request = creation
    registry = creation_registry(db)
    key = registry.accept("owner", request).intent.payload.request_id
    caller = caller_for({"request_id": key, "state": "absent"})
    if error == "wrong_effect":
        caller.wait.return_value = replace(
            caller.wait.return_value, effect_evidence="PROVIDER_REPORTED_EFFECT"
        )
    elif error == "expired":
        caller.wait.return_value = replace(caller.wait.return_value, delivery_status="EXPIRED")
    else:
        caller.wait.side_effect = (
            OSError() if error == "disconnect" else RemoteError(ErrorRecord(error, "private"))
        )
    recovery = CreationRecovery(registry, KernelCoreAgents(caller, "core"))
    report = Mock()
    await recovery.scan(report)
    report.assert_called_once_with(key, code)
    assert caller.close.await_args_list == [call("invocation"), call("handle")]
    await recovery.scan(report)
    assert caller.open.await_count == 1 and registry.store.load_pending(key) is not None


async def test_cancellation_closes_both_references_before_database_close(creation):
    db, request = creation
    registry = creation_registry(db)
    intent = registry.accept("owner", request).intent
    waiting = asyncio.Event()

    async def hold(invocation):
        waiting.set()
        await asyncio.Event().wait()

    caller = caller_for(None)
    caller.wait.side_effect = hold
    recovery = CreationRecovery(registry, KernelCoreAgents(caller, "core"))
    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        async with recover_creations(tasks, recovery):
            await waiting.wait()
        assert caller.close.await_args_list == [call("invocation"), call("handle")]
        assert registry.store.load_pending(intent.payload.request_id) == intent
    caller.invoke.assert_awaited_once()


async def test_bad_head_backoff_and_late_commit_never_starve_next_page(creation):
    db, request = creation
    registry = creation_registry(db)
    for i in range(4):
        registry.accept("owner", replace(request, request_id=str(i)))
    keys = registry.store.pending_keys(None, 10)
    db.execute("UPDATE agent_creations SET payload='{' WHERE core_request_id=?", (keys[0],))
    core = AsyncMock()
    available = {keys[2]: "b" * 32, keys[3]: "c" * 32}

    async def lookup(key):
        return CommittedCreation(key, available[key], "live") if key in available else None

    core.lookup_creation.side_effect = lookup
    recovery = CreationRecovery(registry, core, batch_size=2)
    report = Mock()
    await recovery.scan(report)
    report.assert_called_once_with(keys[0], "CREATION_PENDING")
    core.lookup_creation.assert_awaited_once_with(keys[1])
    await recovery.scan(report)
    assert registry.store.pending_keys(None, 10) == keys[:2]
    await recovery.scan(report)
    await recovery.scan(report)
    assert core.lookup_creation.await_count == 3
    available[keys[1]] = "d" * 32
    await CreationRecovery(registry, core).scan(report)
    assert registry.store.pending_keys(None, 10) == keys[:1]
    core.create.assert_not_awaited()


@pytest.mark.parametrize("owner", ["foreground", "background"])
async def test_front_and_back_share_one_lookup_and_one_registration(creation, owner):
    db, request = creation
    registry = creation_registry(db)
    key = registry.accept("owner", request).intent.payload.request_id
    core = AsyncMock()
    waiting, release = asyncio.Event(), asyncio.Event()

    async def lookup(request_id):
        assert request_id == key and not db.in_transaction
        waiting.set()
        await release.wait()
        return CommittedCreation(key, "a" * 32, "live")

    core.lookup_creation.side_effect = lookup
    recovery = CreationRecovery(registry, core)
    service = AgentCreation(registry, core, recovery)
    report = Mock()
    async with asyncio.timeout(3), asyncio.TaskGroup() as group:
        if owner == "foreground":
            front = group.create_task(service.create(CTX, request))
            await waiting.wait()
            await recovery.scan(report)
        else:
            group.create_task(recovery.scan(report))
            await waiting.wait()
            front = group.create_task(service.create(CTX, request))
            await asyncio.sleep(0)
        release.set()
    assert front.result().changed == (owner == "foreground")
    assert front.result().value.agent_id == "a" * 32
    assert db.execute("SELECT count(*) FROM project_agents").fetchone()[0] == 1
    core.lookup_creation.assert_awaited_once_with(key)
    core.create.assert_not_awaited()
    report.assert_not_called()


@pytest.mark.parametrize("state", ["live", "retiring", "retired"])
async def test_restart_two_databases_after_lost_receipt(tmp_path, state):
    subject_path, core_path = tmp_path / "subject.db", tmp_path / "core.db"
    caller = caller_for(None)
    with (
        open_database(subject_path) as db,
        open_core(core_path) as core,
        closing(AbilityLibrary(core, None, core_tools)) as lib,
    ):
        pid = Projects(db).create("owner", request_id="p", name="项目").value["project_id"]
        tid = (
            TemplateFixture(db)
            .create(
                "owner",
                request_id="t",
                config={"metadata": {"namespace": "demo", "name": "writer"}},
            )
            .value["template_id"]
        )
        request = ProjectAgentCreateInputDTO("a", pid, tid, 1, "助手")

        def lose(invocation):
            _, action, args = caller.invoke.await_args.args
            assert action == "agent_create" and counts(db, core) == (1, 0, 0)
            receipt, created = AgentManagement(core, lib).create(SUBJECT_PRINCIPAL, **args)
            assert created
            if state != "live":
                core.agents.retire(receipt["agent_id"], finish=False)
                if state == "retired":
                    core.agents.retire(receipt["agent_id"], finish=True)
            raise OSError("回执丢失")

        caller.wait.side_effect = lose
        facade, _ = project_agents(db, caller, "core", {"agent_creation_recovery": True})
        with pytest.raises(CreationError) as pending:
            await facade.create(CTX, request)
        assert (
            pending.value.code == "CREATION_PENDING" and pending.value.effect == "EFFECT_OCCURRED"
        )
        assert counts(db, core) == (1, 1, 0)
        Projects(db).archive(project_id=pid, expected_revision=0)
    with open_database(subject_path) as db, open_core(core_path) as core:

        def lookup(invocation):
            _, action, args = caller.invoke.await_args.args
            assert action == LOOKUP
            value = core.agents.creation_receipt(SUBJECT_PRINCIPAL, **args)
            return CallResult(invocation, "COMPLETED", "DISPATCHED", NO_EFFECT, value, None)

        caller.wait.side_effect = lookup
        facade, recovery = project_agents(db, caller, "core", {"agent_creation_recovery": True})
        report = Mock()
        await recovery.scan(report)
        assert counts(db, core) == (1, 1, int(state == "live"))
        assert [c.args[1] for c in caller.invoke.await_args_list] == ["agent_create", LOOKUP]
        if state == "live":
            report.assert_not_called()
            assert not (await facade.create(CTX, request)).changed
        else:
            assert report.call_args.args[1] == "AGENT_RETIRED"
            with pytest.raises(CreationError, match="退役"):
                await facade.create(CTX, request)
            assert counts(db, core) == (1, 1, 0)
        assert sum(c.args[1] == "agent_create" for c in caller.invoke.await_args_list) == 1


@pytest.mark.parametrize("enabled", [True, False, None])
async def test_only_explicit_eligible_retry_can_dispatch_after_absence(creation, enabled):
    db, request = creation
    registry = creation_registry(db)
    intent = registry.accept("owner", request).intent
    key = intent.payload.request_id
    caller = caller_for(None)

    def result(invocation):
        _, action, args = caller.invoke.await_args.args
        if action == LOOKUP:
            assert args == {"request_id": key}
            return CallResult(
                invocation, "COMPLETED", "DISPATCHED", NO_EFFECT, {**args, "state": "absent"}, None
            )
        assert action == "agent_create" and args == encode(intent.payload)
        return CallResult(
            invocation,
            "COMPLETED",
            "DISPATCHED",
            "PROVIDER_REPORTED_EFFECT",
            {"request_id": key, "agent_id": "a" * 32},
            None,
        )

    caller.wait.side_effect = result
    config = {} if enabled is None else {"agent_creation_recovery": enabled}
    facade, recovery = project_agents(db, caller, "core", config)
    if enabled:
        await recovery.scan(Mock())
        caller.open.assert_awaited_once_with("core", actions=[LOOKUP])
    if enabled is False:
        assert recovery is None
        with pytest.raises(CreationError, match="停用"):
            await facade.create(CTX, request)
        caller.open.assert_not_awaited()
        return
    assert (await facade.create(CTX, request)).changed
    assert [c.args[1] for c in caller.invoke.await_args_list] == (
        [LOOKUP, LOOKUP] if enabled else []
    ) + ["agent_create"]


async def test_late_commit_isolated_from_other_principal_and_shared_after_faults(
    creation, tmp_path
):
    db, request = creation
    tid = (
        TemplateFixture(db)
        .create(
            "owner", request_id="clean", config={"metadata": {"namespace": "test", "name": "clean"}}
        )
        .value["template_id"]
    )
    request = replace(request, template_id=tid)
    registry = creation_registry(db)
    intent = registry.accept("owner", request).intent
    key = intent.payload.request_id
    caller = caller_for(None)
    adapter = KernelCoreAgents(caller, "core")
    report = Mock()
    waiting, release = asyncio.Event(), asyncio.Event()
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as lib,
    ):

        async def query(invocation):
            _, action, args = caller.invoke.await_args.args
            assert action == LOOKUP and args == {"request_id": key}
            value = core.agents.creation_receipt(SUBJECT_PRINCIPAL, **args)
            if caller.wait.await_count == 2:
                raise TimeoutError
            if caller.wait.await_count == 3:
                value["request_id"] = "wrong"
            if caller.wait.await_count == 4:
                waiting.set()
                await release.wait()
            return CallResult(invocation, "COMPLETED", "DISPATCHED", NO_EFFECT, value, None)

        caller.wait.side_effect = query
        management = AgentManagement(core, lib)
        other, _ = management.create("outside", request_id=key, name="other")
        await CreationRecovery(registry, adapter).scan(report)
        report.assert_not_called()
        assert counts(db, core) == (1, 1, 0)

        # 原派发迟到。额外的一条 Core 回执始终属于另一主体。
        receipt, created = management.create(SUBJECT_PRINCIPAL, **encode(intent.payload))
        assert created and receipt["agent_id"] != other["agent_id"]
        for code in ("LOOKUP_UNAVAILABLE", "LOOKUP_INVALID"):
            await CreationRecovery(registry, adapter).scan(report)
            report.assert_called_with(key, code)
            assert counts(db, core) == (1, 2, 0)

        recovery = CreationRecovery(registry, adapter)
        service = AgentCreation(registry, adapter, recovery)
        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            tasks.create_task(recovery.scan(report))
            await waiting.wait()
            front = tasks.create_task(service.create(CTX, request))
            await asyncio.sleep(0)
            release.set()
        assert not front.result().changed and front.result().value.agent_id == receipt["agent_id"]
        assert counts(db, core) == (1, 2, 1)
        assert caller.invoke.await_count == 4 and report.call_count == 2


@pytest.mark.parametrize("archive", [None, "project", "template"])
async def test_restart_after_acceptance_before_any_dispatch(tmp_path, archive):
    subject_path, core_path = tmp_path / "subject.db", tmp_path / "core.db"
    caller = caller_for(None)
    config = {"agent_creation_recovery": True}
    with open_database(subject_path) as db, open_core(core_path) as core:
        pid = Projects(db).create("owner", request_id="p", name="项目").value["project_id"]
        tid = (
            TemplateFixture(db)
            .create(
                "owner",
                request_id="t",
                config={"metadata": {"namespace": "demo", "name": "writer"}},
            )
            .value["template_id"]
        )
        request = ProjectAgentCreateInputDTO("a", pid, tid, 1, "助手")
        facade, _ = project_agents(db, caller, "core", config)
        db.execute("""CREATE TRIGGER interrupt AFTER INSERT ON agent_creations
            BEGIN SELECT RAISE(ABORT,'受理中断'); END""")
        with pytest.raises(StorageError) as failure:
            await facade.create(CTX, request)
        assert isinstance(failure.value.__cause__, sqlite3.IntegrityError)
        assert counts(db, core) == (0, 0, 0)
        caller.open.assert_not_awaited()
        db.execute("DROP TRIGGER interrupt")
        intent = creation_registry(db).accept("owner", request).intent
        assert counts(db, core) == (1, 0, 0)
        if archive == "project":
            Projects(db).archive(project_id=pid, expected_revision=0)
        if archive == "template":
            TemplateFixture(db).archive(template_id=tid, expected_revision=1)

    with (
        open_database(subject_path) as db,
        open_core(core_path) as core,
        closing(AbilityLibrary(core, None, core_tools)) as lib,
    ):

        def respond(invocation):
            _, action, args = caller.invoke.await_args.args
            assert counts(db, core) == (1, 0, 0)
            if action == LOOKUP:
                value = core.agents.creation_receipt(SUBJECT_PRINCIPAL, **args)
                assert value == {"request_id": intent.payload.request_id, "state": "absent"}
                return CallResult(invocation, "COMPLETED", "DISPATCHED", NO_EFFECT, value, None)
            assert not archive and action == "agent_create" and args == encode(intent.payload)
            value, created = AgentManagement(core, lib).create(SUBJECT_PRINCIPAL, **args)
            assert created and counts(db, core) == (1, 1, 0)
            return CallResult(
                invocation, "COMPLETED", "DISPATCHED", "PROVIDER_REPORTED_EFFECT", value, None
            )

        caller.wait.side_effect = respond
        facade, recovery = project_agents(db, caller, "core", config)
        report = Mock()
        await recovery.scan(report)
        report.assert_not_called()
        assert counts(db, core) == (1, 0, 0)
        if archive:
            with pytest.raises(CreationError) as pending:
                await facade.create(CTX, request)
            assert pending.value.code == "CREATION_PENDING" and pending.value.effect == "NO_EFFECT"
            assert counts(db, core) == (1, 0, 0)
        else:
            assert (await facade.create(CTX, request)).changed
            assert counts(db, core) == (1, 1, 1)
        assert [c.args[1] for c in caller.invoke.await_args_list] == [LOOKUP, LOOKUP] + (
            [] if archive else ["agent_create"]
        )


@pytest.mark.parametrize("enabled", [True, None])
async def test_paused_never_accepts_or_redispatches_even_when_writable(creation, enabled):
    db, request = creation
    registry = creation_registry(db)
    key = registry.accept("owner", request).intent.payload.request_id
    caller = caller_for({"request_id": key, "state": "absent"})
    config = {"agent_creation_paused": True}
    if enabled:
        config["agent_creation_recovery"] = True
    service, _ = project_agents(db, caller, "core", config)
    with pytest.raises(CreationError, match="暂停") as pending:
        await service.create(CTX, request)
    assert pending.value.effect == "NO_EFFECT" and pending.value.code == "CREATION_PENDING"
    assert [c.args[1] for c in caller.invoke.await_args_list] == ([LOOKUP] if enabled else [])
    assert registry.store.load_pending(key) is not None
    with pytest.raises(ValueError, match="agent_creation_paused"):
        project_agents(db, caller, "core", {"agent_creation_paused": 1})
