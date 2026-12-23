"""跨库退役与主库清退提交的失败、恢复和身份边界。"""

import sqlite3
from unittest.mock import AsyncMock

import pytest
from ghrah_subject.adapters.persistence.member_writer import SQLiteMemberTransaction
from ghrah_subject.agent_deletion import AgentDeletions
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.bootstrap.rooms import member_commands, room_commands
from ghrah_subject.entity.common import StorageError, SubjectError
from ghrah_subject.entity.room_directory import RoomArchiveInputDTO, RoomCreateInputDTO
from ghrah_subject.entity.room_members import RoomMemberAddInputDTO, RoomMemberRemoveInputDTO
from ghrah_subject.routing.actions import Action
from ghrah_subject.service.room_members.commands import retire_members
from ghrah_subject.storage import open_database, transaction
from ghrah_subject.workspaces import Workspaces

from .conftest import Sample
from .host import SubjectHarness


def _delete(sample: Sample) -> dict:
    return {
        "project_id": sample.project,
        "agent_id": sample.agent,
        "expected_revision": 0,
        "confirm": True,
    }


async def _prepare(db: sqlite3.Connection, sample: Sample) -> str:
    # 本场景只保留目标 Agent 的一项删除意图。
    db.execute("DELETE FROM agent_deletions WHERE agent_id=?", (sample.deleting,))
    db.execute("UPDATE project_agents SET description='原简介' WHERE agent_id=?", (sample.agent,))
    rooms = room_commands(db)
    third = rooms.create(
        "owner", RoomCreateInputDTO(sample.project, "exited", "已退出室")
    ).value.room_id
    branches = AsyncMock()
    branches.read_branch.return_value = sample.branch
    members = member_commands(db, branches)
    for room in (sample.room, sample.other, third):
        await members.add(RoomMemberAddInputDTO(sample.project, room, sample.agent, 0))
    rooms.archive(RoomArchiveInputDTO(sample.project, sample.other, 1))
    members.remove(RoomMemberRemoveInputDTO(sample.project, third, sample.agent, 1))
    with Workspaces(db).open(sample.project) as workspace:
        workspace.execute("INSERT INTO agents(agent_id) VALUES(?)", (sample.agent,))
    return third


def _facts(db: sqlite3.Connection, sample: Sample, third: str, *, finished: bool) -> None:
    for room, revision, active in [
        (sample.room, 1, True),
        (sample.other, 2, True),
        (third, 2, False),
    ]:
        row = db.execute(
            """SELECT revision,active,default_branch_id,archived
             FROM rooms JOIN room_members USING(room_id) WHERE agent_id=? AND room_id=?""",
            (sample.agent, room),
        ).fetchone()
        assert tuple(row) == (
            revision + int(active and finished),
            int(active and not finished),
            sample.branch,
            int(room == sample.other),
        )
    agent = AgentStore(db).get(project_id=sample.project, agent_id=sample.agent)
    assert agent["description"] == ("" if finished else "原简介")
    assert agent["revision"] == int(finished) and agent["archived"] == finished
    assert agent["deletion_state"] == ("deleted" if finished else "deleting")
    assert not db.in_transaction


def _coordinator(db: sqlite3.Connection, sample: Sample, log: list[str]) -> AgentDeletions:
    class TracedWorkspaces(Workspaces):
        def forget_agent(self, project_id: str, agent_id: str) -> None:
            """真实清理另一库，记录外部操作顺序。"""
            assert not db.in_transaction
            assert (project_id, agent_id) == (sample.project, sample.agent)
            log.append("workspace")
            super().forget_agent(project_id, agent_id)

    async def retire(action: str, args: dict) -> dict:
        assert not db.in_transaction
        assert action == "agent_retire" and args["agent_id"] == sample.agent
        log.append("finish" if args["finish"] else "retire")
        return {}

    async def stop(action: str, project_id: str, agent_id: str) -> dict:
        assert not db.in_transaction
        assert (action, project_id, agent_id) == ("stop", sample.project, sample.agent)
        log.append("stop")
        return {"desired_state": "stopped", "instance_id": None}

    return AgentDeletions(db, AgentStore(db), TracedWorkspaces(db), retire, stop)


@pytest.mark.parametrize("table", ["rooms", "room_members", "project_agents", "agent_deletions"])
async def test_main_commit_rolls_back_and_recovery_uses_current_relations(
    sample: Sample, host: SubjectHarness, table: str
) -> None:
    """外部清理已完成，任意主库更新落空都保留待恢复状态。"""
    log = []
    expected = ["retire", "stop", "finish", "workspace"]
    with open_database(sample.path) as db:
        third = await _prepare(db, sample)
        deletions = _coordinator(db, sample, log)
        db.execute(
            f"CREATE TEMP TRIGGER drop_write BEFORE UPDATE ON {table} "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
        with pytest.raises(StorageError):
            await deletions.delete(**_delete(sample))
        assert log == expected
        _facts(db, sample, third, finished=False)
        with Workspaces(db).open(sample.project) as workspace:
            assert not workspace.execute("SELECT 1 FROM agents").fetchall()
            workspace_revision = workspace.execute("SELECT revision FROM meta").fetchone()[0]
    async with host.running():
        await host.request(
            "room_chat_send",
            {**sample.target, "client_request_id": "denied", "text": "禁止新投递"},
            error="ROOM_READ_ONLY",
        )
        await host.request(
            "room_member_add", {**sample.target, "expected_revision": 1}, error="AGENT_RETIRED"
        )
        assert not host.rows("SELECT 1 FROM room_turns")
    with open_database(sample.path) as db:
        _facts(db, sample, third, finished=False)
        db.execute("UPDATE projects SET archived=1 WHERE project_id=?", (sample.project,))
        deletions = _coordinator(db, sample, log)
        trace = []
        db.set_trace_callback(trace.append)
        await deletions.recover_next()
        db.set_trace_callback(None)
        assert log == expected * 2
        assert trace.count("BEGIN IMMEDIATE") == trace.count("COMMIT") == 1
        assert trace.index("BEGIN IMMEDIATE") < next(
            i for i, s in enumerate(trace) if s.startswith("UPDATE rooms")
        )
        _facts(db, sample, third, finished=True)
        with Workspaces(db).open(sample.project) as workspace:
            assert (
                workspace.execute("SELECT revision FROM meta").fetchone()[0] == workspace_revision
            )
        before = tuple(db.iterdump())
        await deletions.recover_next()
        assert (await deletions.delete(**_delete(sample))).reported_effect == "NO_EFFECT"
        assert log == expected * 2 and tuple(db.iterdump()) == before
    with open_database(sample.path) as db:
        _facts(db, sample, third, finished=True)
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA user_version").fetchone()[0] == 15


async def test_busy_core_withdraws_only_current_intent(sample: Sample) -> None:
    """忙碌时撤销删除，不触发停机、跨库清理和关系停用。"""
    with open_database(sample.path) as db:
        await _prepare(db, sample)
        busy = AsyncMock(side_effect=SubjectError("AGENT_BUSY", "忙碌"))
        stop = AsyncMock()
        deletions = AgentDeletions(db, AgentStore(db), Workspaces(db), busy, stop)
        before = tuple(db.iterdump())
        with pytest.raises(SubjectError) as exc:
            await deletions.delete(**_delete(sample))
        assert exc.value.code == "AGENT_BUSY"
        assert tuple(db.iterdump()) == before
        stop.assert_not_called()
        with Workspaces(db).open(sample.project) as workspace:
            assert workspace.execute("SELECT agent_id FROM agents").fetchone()[0] == sample.agent


async def test_retirement_requires_transaction_identity_and_pending_intent(sample: Sample) -> None:
    """清退无外部动作，且原身份、项目、未完成意图及外层事务缺一不可。"""
    assert "retire_members" not in Action
    with open_database(sample.path) as db:
        await _prepare(db, sample)
        tx = SQLiteMemberTransaction(db)
        with pytest.raises(StorageError):
            retire_members(tx, sample.project, sample.agent)
        with transaction(db), pytest.raises(SubjectError):
            retire_members(tx, sample.project, sample.agent)
        db.execute("INSERT INTO agent_deletions(agent_id) VALUES(?)", (sample.agent,))
        before = tuple(db.iterdump())
        with transaction(db), pytest.raises(SubjectError):
            retire_members(tx, sample.foreign, sample.agent)
        assert tuple(db.iterdump()) == before
        db.execute("UPDATE agent_deletions SET finished=1")
        with transaction(db), pytest.raises(SubjectError):
            retire_members(tx, sample.project, sample.agent)
