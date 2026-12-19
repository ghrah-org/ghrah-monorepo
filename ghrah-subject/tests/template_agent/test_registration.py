"""登记只接受原请求的稳定身份。关系和意图同成同败。"""

import sqlite3
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.bootstrap.composition import creation_registry
from ghrah_subject.bootstrap.rooms import member_commands, room_commands
from ghrah_subject.entity.common import SubjectError
from ghrah_subject.entity.creation import CoreReceipt
from ghrah_subject.entity.room_directory import RoomCreateInputDTO
from ghrah_subject.entity.room_members import RoomMemberAddInputDTO
from ghrah_subject.projects import Projects
from template_fixture import TemplateFixture


def test_conditional_backfill_rolls_back_and_preserves_original(creation):
    db, request = creation
    registry = creation_registry(db)
    intent = registry.accept("owner", request).intent
    receipt = CoreReceipt(intent.payload.request_id, "a" * 32, "EFFECT_OCCURRED")
    for invalid in [
        replace(receipt, request_id=request.request_id),
        replace(receipt, agent_id="bad"),
    ]:
        with pytest.raises(SubjectError):
            registry.register(intent, invalid)
    for forged in [
        replace(intent, principal="other"),
        replace(intent, identity=replace(intent.identity, template_revision=2)),
    ]:
        with pytest.raises(SubjectError):
            registry.register(forged, receipt)
    db.execute("""CREATE TRIGGER ignore_backfill BEFORE UPDATE ON agent_creations
        BEGIN SELECT RAISE(IGNORE); END""")
    with pytest.raises(SubjectError, match="回执"):
        registry.register(intent, receipt)
    assert not db.execute("SELECT 1 FROM project_agents").fetchall()
    db.execute("DROP TRIGGER ignore_backfill")
    assert registry.accept("owner", request).intent == intent
    TemplateFixture(db).archive(template_id=request.template_id, expected_revision=2)
    assert registry.register(intent, receipt).changed
    AgentStore(db).update(
        project_id=request.project_id,
        agent_id=receipt.agent_id,
        expected_revision=0,
        name="改名",
        description="",
    )
    assert registry.register(intent, receipt).value.name == "改名"
    with pytest.raises(SubjectError):
        registry.register(intent, replace(receipt, agent_id="b" * 32))
    db.execute("UPDATE project_agents SET template_revision=2")
    with pytest.raises(SubjectError):
        registry.accept("owner", request)


async def test_room_only_accepts_explicit_writable_registered_identity(creation):
    db, request = creation
    registry = creation_registry(db)
    agents = AgentStore(db)
    project = request.project_id
    foreign = Projects(db).create("owner", request_id="other", name="异项目").value["project_id"]
    room = room_commands(db).create("owner", RoomCreateInputDTO(project, "r", "房间")).value
    read_branch = AsyncMock(return_value="f" * 32)
    branches = AsyncMock()
    branches.read_branch = read_branch
    members = member_commands(db, branches)
    for key in "abcde":
        item = replace(request, request_id=key, project_id=foreign if key == "e" else project)
        intent = registry.accept("owner", item).intent
        if key == "b":
            pending = intent
            continue
        registry.register(
            intent, CoreReceipt(intent.payload.request_id, key * 32, "EFFECT_OCCURRED")
        )
    agents.archive(project_id=project, agent_id="c" * 32, expected_revision=0, archived=True)
    db.execute("INSERT INTO agent_deletions(agent_id) VALUES (?)", ("d" * 32,))
    for key in "ade":
        with pytest.raises(SubjectError):
            registry.register(
                pending, CoreReceipt(pending.payload.request_id, key * 32, "EFFECT_OCCURRED")
            )
    assert (
        db.execute("SELECT agent_id FROM agent_creations WHERE request_id='b'").fetchone()[0]
        is None
    )
    assert not db.execute("SELECT 1 FROM room_members").fetchall()
    assert not db.execute("SELECT 1 FROM project_workspaces").fetchall()
    scope = dict(project_id=project, room_id=room.room_id, expected_revision=room.revision)
    for key, code in zip(
        "bcde", ("NOT_FOUND", "AGENT_ARCHIVED", "AGENT_RETIRED", "NOT_FOUND"), strict=True
    ):
        with pytest.raises(SubjectError) as failure:
            await members.add(RoomMemberAddInputDTO(**scope, agent_id=key * 32))
        assert failure.value.code == code
    assert not db.execute("SELECT 1 FROM room_members").fetchall()
    read_branch.assert_not_awaited()
    assert (await members.add(RoomMemberAddInputDTO(**scope, agent_id="a" * 32))).changed
    read_branch.assert_awaited_once_with("a" * 32, None)
    assert (
        db.execute("SELECT revision FROM rooms WHERE room_id=?", (room.room_id,)).fetchone()[0] == 1
    )
    assert not db.execute("SELECT 1 FROM project_workspaces").fetchall()


def test_replay_uses_frozen_candidates_and_projects_only_public_columns(creation):
    db, request = creation
    registry = creation_registry(db)
    intent = registry.accept("owner", request).intent
    narrowed = replace(request, request_id="narrowed", abilities=intent.payload.abilities[:1])
    registry.accept("owner", narrowed)
    other = registry.accept("other", request).intent
    assert other.payload.request_id != intent.payload.request_id
    db.execute("ALTER TABLE project_agents ADD COLUMN internal_note TEXT DEFAULT 'private'")

    def guard(op, table, column, *_):
        if (
            op == sqlite3.SQLITE_READ
            and table == "agent_templates"
            and column in ("available_members", "prompt")
        ):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(guard)
    try:
        assert registry.accept("owner", request).intent == intent
        with pytest.raises(SubjectError) as conflict:
            registry.accept("owner", replace(narrowed, abilities=None))
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        registered = registry.register(
            intent, CoreReceipt(intent.payload.request_id, "a" * 32, "EFFECT_OCCURRED")
        )
        assert registry.accept("owner", request).relation == registered.value
        agents = AgentStore(db)
        row = agents.get(project_id=request.project_id, agent_id="a" * 32)
        assert "internal_note" not in row
        assert agents.list(project_id=request.project_id)["items"] == [row]
    finally:
        db.set_authorizer(None)
