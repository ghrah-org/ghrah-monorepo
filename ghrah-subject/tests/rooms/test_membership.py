"""成员关系、跨组件分支复核及修订竞争。"""

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.bootstrap.rooms import member_commands, room_commands
from ghrah_subject.entity.common import CallContext, StorageError, SubjectError
from ghrah_subject.entity.room_directory import RoomArchiveInputDTO
from ghrah_subject.entity.room_members import (
    MemberKey,
    MemberRevision,
    Membership,
    MemberState,
    RoomMemberAddInputDTO,
    RoomMemberRemoveInputDTO,
    RoomMemberSetDefaultBranchInputDTO,
)
from ghrah_subject.service.room_members.commands import RoomMemberCommands
from ghrah_subject.storage import open_database
from jsonschema import Draft202012Validator

from .conftest import Sample
from .host import BROWSER, SubjectHarness

CTX = CallContext("observer", "/browser", "inv", 12345.0)
SECOND = "f" * 32
ADD = "room_member_add"
REMOVE = "room_member_remove"
SWITCH = "room_member_set_default_branch"
SCHEMAS = Path(__file__).resolve().parents[2] / "protocol/subject/project"


class Memory:
    def __init__(self, sample: Sample) -> None:
        self.sample = sample
        self.value = MemberState(False, False, 0, False, False, None)
        self.writing = False

    def state(self, key: MemberKey) -> MemberState:
        """返回固定成员的不可变快照。"""
        assert key.room_id == self.sample.room and key.agent_id == self.sample.agent
        return self.value

    @contextmanager
    def transaction(self) -> Iterator[Memory]:
        """只允许一个外层提交。"""
        assert not self.writing
        self.writing = True
        old = self.value
        try:
            yield self
        except BaseException:
            self.value = old
            raise
        finally:
            self.writing = False

    def change(
        self, request: MemberRevision, previous: Membership | None, member: Membership
    ) -> None:
        """条件写绑定原修订和关系。"""
        assert self.writing and self.value.member == previous and previous != member
        assert self.value.revision == request.expected_revision
        self.value = replace(self.value, revision=self.value.revision + 1, member=member)


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_member_lifecycle_and_branch_selection(sample: Sample, backend: str) -> None:
    """同一套断言覆盖显式指定、重入、切换、退室和零效果。"""
    with open_database(sample.path) as db:
        memory = Memory(sample)
        branches = AsyncMock()

        def select(agent: str, branch: str | None) -> str:
            assert not db.in_transaction and not memory.writing
            assert agent == sample.agent
            return branch or sample.branch

        branches.read_branch.side_effect = select
        commands = (
            RoomMemberCommands(memory, branches)
            if backend == "memory"
            else member_commands(db, branches)
        )
        add = RoomMemberAddInputDTO(**sample.target, expected_revision=0)
        first = await commands.add(add)
        assert first.changed and first.value.default_branch_id == sample.branch
        branches.read_branch.assert_awaited_once_with(sample.agent, None)
        with pytest.raises(SubjectError) as stale:
            await commands.add(add)
        assert stale.value.code == "REVISION_CONFLICT" and branches.read_branch.await_count == 1
        same = await commands.add(replace(add, expected_revision=1))
        assert not same.changed and same.value == first.value
        switch = RoomMemberSetDefaultBranchInputDTO(
            **sample.target, expected_revision=1, branch_id=SECOND
        )
        changed = await commands.set_default_branch(CTX, switch)
        assert changed.changed and changed.value == replace(
            first.value, revision=2, default_branch_id=SECOND
        )
        branches.check_branch.assert_awaited_once_with(CTX, sample.agent, SECOND)
        with pytest.raises(SubjectError) as stale:
            await commands.set_default_branch(CTX, switch)
        assert stale.value.code == "REVISION_CONFLICT" and branches.check_branch.await_count == 1
        assert not (
            await commands.set_default_branch(CTX, replace(switch, expected_revision=2))
        ).changed
        remove = RoomMemberRemoveInputDTO(**sample.target, expected_revision=2)
        left = commands.remove(remove)
        assert left.changed and left.value == replace(changed.value, revision=3, active=False)
        with pytest.raises(SubjectError) as stale:
            commands.remove(remove)
        assert stale.value.code == "REVISION_CONFLICT"
        assert not commands.remove(replace(remove, expected_revision=3)).changed
        with pytest.raises(SubjectError) as denied:
            await commands.set_default_branch(CTX, replace(switch, expected_revision=3))
        assert denied.value.code == "ROOM_READ_ONLY" and branches.check_branch.await_count == 2
        rejoined = await commands.add(replace(add, expected_revision=3))
        assert rejoined.value == replace(changed.value, revision=4)
        branches.read_branch.assert_awaited_with(sample.agent, SECOND)
        explicit = await commands.add(replace(add, expected_revision=4, branch_id=sample.branch))
        assert explicit.value == replace(first.value, revision=5)
        branches.read_branch.assert_awaited_with(sample.agent, sample.branch)
        if backend == "sqlite":
            db.execute("UPDATE project_agents SET archived=1 WHERE agent_id=?", (sample.agent,))
        else:
            memory.value = replace(memory.value, agent_archived=True)
        assert commands.remove(replace(remove, expected_revision=5)).value.revision == 6


@pytest.mark.parametrize("action", [ADD, SWITCH])
@pytest.mark.parametrize(
    "interleaving", ["project", "room", "archive", "delete", "leave", "branch", "raw"]
)
async def test_recheck_after_core_wait(sample: Sample, action: str, interleaving: str) -> None:
    """第二连接在检查分支期间提交。返回的旧结果不可覆盖新资格或关系。"""
    started, release = asyncio.Event(), asyncio.Event()
    with (
        open_database(sample.path) as db,
        closing(sqlite3.connect(sample.path, isolation_level=None, timeout=0.25)) as other,
    ):
        other.row_factory = sqlite3.Row
        other.execute("PRAGMA foreign_keys=ON")
        branches = AsyncMock()
        branches.read_branch.return_value = sample.branch
        commands = member_commands(db, branches)
        await commands.add(RoomMemberAddInputDTO(**sample.target, expected_revision=0))

        async def paused(*args):
            assert not db.in_transaction
            started.set()
            await release.wait()
            return SECOND

        branches.check_branch.side_effect = branches.read_branch.side_effect = paused
        args = {**sample.target, "expected_revision": 1, "branch_id": SECOND}
        operation = (
            commands.add(RoomMemberAddInputDTO(**args))
            if action == ADD
            else commands.set_default_branch(CTX, RoomMemberSetDefaultBranchInputDTO(**args))
        )
        async with asyncio.timeout(5):
            task = asyncio.create_task(operation)
            try:
                await started.wait()
                error = "REVISION_CONFLICT"
                if interleaving == "project":
                    other.execute(
                        "UPDATE projects SET archived=1 WHERE project_id=?", (sample.project,)
                    )
                    error = "PROJECT_ARCHIVED"
                elif interleaving == "room":
                    room_commands(other).archive(
                        RoomArchiveInputDTO(**sample.scope, expected_revision=1)
                    )
                elif interleaving == "archive":
                    other.execute(
                        "UPDATE project_agents SET archived=1 WHERE agent_id=?", (sample.agent,)
                    )
                    error = "AGENT_ARCHIVED" if action == ADD else "ROOM_READ_ONLY"
                elif interleaving == "delete":
                    other.execute(
                        "INSERT INTO agent_deletions(agent_id) VALUES(?)", (sample.agent,)
                    )
                    error = "AGENT_RETIRED" if action == ADD else "ROOM_READ_ONLY"
                elif interleaving == "leave":
                    member_commands(other, branches).remove(
                        RoomMemberRemoveInputDTO(**sample.target, expected_revision=1)
                    )
                elif interleaving == "branch":
                    await member_commands(other, AsyncMock()).set_default_branch(
                        CTX, RoomMemberSetDefaultBranchInputDTO(**args)
                    )
                else:
                    other.execute("UPDATE room_members SET default_branch_id=?", ("e" * 32,))
                before = tuple(other.iterdump())
            finally:
                release.set()
            with pytest.raises(SubjectError) as rejected:
                await task
            assert rejected.value.code == error
            assert not db.in_transaction and tuple(db.iterdump()) == before


@pytest.mark.parametrize("failure", ["membership", "revision"])
async def test_revision_and_relation_roll_back_together(sample: Sample, failure: str) -> None:
    """关系或修订写入被静默阻止时，整个命令回滚。"""
    with open_database(sample.path) as db:
        operation = "INSERT ON room_members" if failure == "membership" else "UPDATE ON rooms"
        db.execute(f"CREATE TEMP TRIGGER lost BEFORE {operation} BEGIN SELECT RAISE(IGNORE); END")
        branches = AsyncMock()
        branches.read_branch.return_value = sample.branch
        commands = member_commands(db, branches)
        before = tuple(db.iterdump())
        trace = []
        db.set_trace_callback(trace.append)
        with pytest.raises(StorageError):
            await commands.add(RoomMemberAddInputDTO(**sample.target, expected_revision=0))
        db.set_trace_callback(None)
        assert trace.count("BEGIN IMMEDIATE") == 1 and trace[-1] == "ROLLBACK"
        assert not db.in_transaction and tuple(db.iterdump()) == before


async def test_public_member_schemas_and_effects(host: SubjectHarness, sample: Sample) -> None:
    """逐项验证契约、路径参数、调用次数与动作效果。"""
    async with host.running():
        for action, rev, extra, remote, changed in [
            (ADD, 0, {}, ["project_agent_branch_default"], True),
            (SWITCH, 1, {"branch_id": sample.branch}, ["room_branch_check"], False),
            (REMOVE, 1, {}, [], True),
        ]:
            body = {**sample.target, "expected_revision": rev, **extra}
            spec = yaml.safe_load((SCHEMAS / f"{action}.yaml").read_text())
            assert spec["kind"] == "command"
            for invalid in (
                {"expected_revision": False},
                {"expected_revision": -1},
                {"changed": True},
                {"principal": "owner"},
            ):
                await host.request(action, {**body, **invalid}, error="INVALID_ARGUMENT")
            if action == SWITCH:
                await host.request(
                    action,
                    {k: v for k, v in body.items() if k != "branch_id"},
                    error="INVALID_ARGUMENT",
                )
            elif action == REMOVE:
                await host.request(
                    action, {**body, "branch_id": sample.branch}, error="INVALID_ARGUMENT"
                )
            result = await host.request(
                action,
                body,
                changed=changed,
                revision=int(changed),
                calls=remote,
                path=f"/projects/{sample.project}/rooms/{sample.room}",
            )
            assert result == {
                "agent_id": sample.agent,
                "room_id": sample.room,
                "default_branch_id": sample.branch,
                "revision": rev + int(changed),
                "active": action != REMOVE,
            }
            for key, value in [("input", body), ("input", spec["example"]), ("output", result)]:
                Draft202012Validator.check_schema(spec[key])
                Draft202012Validator(spec[key]).validate(value)


@pytest.mark.parametrize("action", [ADD, SWITCH])
@pytest.mark.parametrize("bad", ["branch", "head", "empty", "shape", "offline"])
async def test_unverified_core_result_never_commits(
    host: SubjectHarness, sample: Sample, action: str, bad: str
) -> None:
    """核对两个 Core 入口的真实回执处理，错误或不可确认时不写本地。"""
    async with host.running():
        await host.join()
        receipt = {"branch_id": SECOND, "head_node_id": "head"}
        if bad == "branch":
            receipt["branch_id"] = sample.branch
        if bad == "head":
            receipt.pop("head_node_id")
        if bad == "empty":
            receipt["head_node_id"] = " "
        if bad == "shape":
            receipt = []
        if action == ADD:
            host.caller.call.side_effect = OSError() if bad == "offline" else None
            host.caller.call.return_value = receipt
        else:
            from ghrah_kernel.kernel_client import CallResult

            host.caller.invoke.side_effect = OSError() if bad == "offline" else None
            host.caller.invoke.return_value = CallResult(
                "call", "COMPLETED", "DISPATCHED", "PROVIDER_REPORTED_NO_EFFECT", receipt, None
            )
        with pytest.raises(ProviderFault) as exc:
            await host.invoke(
                replace(BROWSER, deadline=CTX.deadline),
                action,
                {**sample.target, "expected_revision": 1, "branch_id": SECOND},
            )
        if action == SWITCH:
            assert host.caller.invoke.await_args.kwargs["deadline"] == CTX.deadline
        if action == SWITCH and bad != "offline":
            assert (exc.value.code, exc.value.effect) == ("BRANCH_NOT_FOUND", "NO_EFFECT")
        else:
            assert (exc.value.code, exc.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        assert host.rows("SELECT default_branch_id,active FROM room_members") == [
            (sample.branch, 1)
        ]
        assert host.rows("SELECT revision FROM rooms WHERE room_id=?", sample.room) == [(1,)]


async def test_delivery_consumers_follow_branch_and_exit(sample: Sample) -> None:
    """目录、归档保护、继续执行和受管发件都读取实际关系。"""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ghrah_core.project_runtime.manager_contract import BRANCH_UPDATE
    from ghrah_subject.agent_manager import AgentManager
    from ghrah_subject.agent_manager_contract import TURN_RESUME
    from ghrah_subject.agent_messages import CORE_PRINCIPAL, AgentMessages
    from ghrah_subject.agent_store import AgentStore
    from ghrah_subject.bootstrap.room_queries import room_queries

    with open_database(sample.path) as db:
        rooms = room_queries(db)
        agents = AgentStore(db)
        core = AsyncMock(return_value={"changed": False})
        manager = AgentManager(agents, rooms, core)
        branches = AsyncMock()
        branches.read_branch.return_value = sample.branch
        commands = member_commands(db, branches)
        scope = {"project_id": sample.project, "agent_id": sample.agent}
        await commands.add(RoomMemberAddInputDTO(**sample.target, expected_revision=0))
        await commands.set_default_branch(
            CTX,
            RoomMemberSetDefaultBranchInputDTO(
                **sample.target, expected_revision=1, branch_id=SECOND
            ),
        )
        detail = await manager.directory(**sample.target)
        reference = detail["room_delivery"]
        assert reference["default_branch_id"] == SECOND and reference["active"]
        assert (await manager.directory(**scope))["room_deliveries"] == [reference]
        assert manager.turn_admission(**sample.target, branch_id=SECOND)["admitted"]
        core.reset_mock()
        with pytest.raises(SubjectError) as blocked:
            await manager.branch_write(BRANCH_UPDATE, **scope, branch_id=SECOND, archive=True)
        assert blocked.value.code == "BRANCH_DEFAULT"
        commands.remove(RoomMemberRemoveInputDTO(**sample.target, expected_revision=2))
        with pytest.raises(SubjectError) as resume:
            await manager.branch_write(TURN_RESUME, **sample.target, branch_id=SECOND)
        assert resume.value.code == "ROOM_READ_ONLY"
        with pytest.raises(SubjectError) as admission:
            manager.turn_admission(**sample.target, branch_id=SECOND)
        assert admission.value.code == "ROOM_READ_ONLY"
        core.assert_not_awaited()
        caller = AsyncMock()
        access = Mock()
        access.for_instance.return_value = SimpleNamespace(project_id=sample.project)
        messages = AgentMessages(caller, access, agents, rooms.directory)
        with pytest.raises(SubjectError) as send:
            await messages.send_managed(
                replace(BROWSER, principal=CORE_PRINCIPAL),
                address={
                    "agent_id": sample.agent,
                    "instance_id": "1" * 32,
                    "branch_id": SECOND,
                    "room_id": sample.room,
                },
                arguments={"target_agent_id": sample.agent, "branch_id": SECOND},
            )
        assert send.value.code == "ROOM_READ_ONLY"
        caller.open.assert_not_awaited()
        await manager.branch_write(BRANCH_UPDATE, **scope, branch_id=SECOND, archive=True)
        core.assert_awaited_once()
        assert (await manager.directory(**scope))["room_deliveries"] == []
        assert (await manager.directory(**sample.target))["room_delivery"] == {
            **reference,
            "active": False,
            "revision": 3,
        }


async def test_offline_core_keeps_local_reads_without_retry(
    host: SubjectHarness, sample: Sample
) -> None:
    """分支和执行状态无法确认时，不重发操作，仍可读取本地目录与已完成附件。"""
    async with host.running():
        await host.join()
        token = await host.request("room_attachment_reserve", sample.scope, changed=True)
        upload = await host.request(
            "room_attachment_begin", {**token, "filename": "样本.txt"}, changed=True
        )
        await host.request("room_attachment_append", {**upload, "data": "YWJj"}, changed=True)
        attachment = await host.request("room_attachment_finish", upload, changed=True)
        host.caller.open.reset_mock()
        host.caller.open.side_effect = OSError()
        for action, extra in [(SWITCH, {"expected_revision": 1}), ("project_agent_turn_pause", {})]:
            with pytest.raises(ProviderFault) as failure:
                await host.invoke(BROWSER, action, {**sample.target, "branch_id": SECOND, **extra})
            assert (failure.value.code, failure.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        assert (await host.request("room_get", sample.scope))["revision"] == 1
        [member] = (await host.request("room_member_list", sample.scope))["items"]
        assert member["default_branch_id"] == sample.branch
        part = await host.request(
            "room_attachment_read", {**sample.scope, "attachment_id": attachment["attachment_id"]}
        )
        assert part["data"] == "YWJj"
        assert host.caller.open.await_count == 2
        assert host.calls == ["project_agent_branch_default"]
