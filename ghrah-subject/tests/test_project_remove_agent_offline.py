# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""``project_remove_agent``：runtime 已离线时仍可删除 Project 定义。

C3 端口化把 terminate 的失败从稳定码（``agent_identity_mismatch`` /
``agent_not_found``）改成 ``ApiError`` 文本（``NOT_FOUND: agent '<id>' is not
online``）。旧判定只认稳定码，导致「spawn 失败或已停止」的 Agent 删除被拒
（定义保留、运行侧本来就没有实例）。本文件锁定两条语义：

1. 「运行侧已无该 Agent」的两种形态都视为已终止，继续删定义；
2. 真正的终止失败仍拒绝删除，避免留下「定义已删、实例仍在跑」的游离 Agent。

另锁定删除的另外两个联带行为：忙碌（``runtime.busy=true``）时拒绝删除；
删除成功后清掉项目内所有 Room 中该 Agent 的成员关系（日志保留）。
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ghrah.ability.access import AbilityAccessStore, AccessIdentity, GrantPolicy
from ghrah.core.agents import AgentInstanceStore
from ghrah.core.unit import CoreUnitConfig
from ghrah.core.wiring import build_core_port
from ghrah.protocol.errors import ApiError
from ghrah.protocol.payloads.entity import AgentEntityPayload
from ghrah.protocol.problem import Problem, ProblemCode
from ghrah.protocol.types import RoomStatus, RoomSubjectType
from ghrah.protocol.views.core import AgentAssemblySpec, AgentConfigPatch

from ghrah.subject.errors import StableError
from ghrah.subject.project.manager import ProjectManager, _is_terminate_absent
from ghrah.subject.project.models import (
    AgentDeletionState,
    AgentRecord,
    ProjectRecord,
    make_project_record,
)
from ghrah.subject.project.store import ProjectStore
from ghrah.subject.room.manager import RoomManager
from ghrah.subject.room.models import (
    RoomRecord,
    make_room_log_record,
    make_room_member,
    make_room_record,
)
from ghrah.subject.room.store import RoomStore
from ghrah.subject.runtime.core_ports import CorePorts
from ghrah.subject.runtime.port_transport import PortClusterTransport
from ghrah.subject.sandbox.workspace import WorkspaceManager

AGENT_ID = "a" * 32
OTHER_AGENT_ID = "b" * 32
AGENT_NAME = "requirement"


class _FakeHandle:
    """假句柄：实现删除路径用到的 ``delete_assembly`` 与运行态读取。"""

    def __init__(
        self,
        delete_result: dict[str, Any] | None = None,
        *,
        raise_exc: Exception | None = None,
        busy: bool = False,
        project_id: str = "",
    ) -> None:
        self._delete_result = delete_result or {"success": True, "data": {}}
        self._raise_exc = raise_exc
        self._busy = busy
        self.project_id = project_id
        self.delete_calls: list[str] = []
        self.runtime_calls: list[str] = []

    @property
    def is_connected(self) -> bool:
        return True

    async def get_entity_runtime(self, agent_id: str) -> dict[str, Any]:
        self.runtime_calls.append(agent_id)
        return {"availability": "online", "incarnation_id": "x", "busy": self._busy}

    async def delete_assembly(self, agent_id: str) -> dict[str, Any]:
        self.delete_calls.append(agent_id)
        if self._raise_exc is not None:
            raise self._raise_exc
        return self._delete_result


class _FakeDeleteAgents:
    """端口面：成功返回 ``None``，失败抛异常（与 CorePort 契约一致）。"""

    def __init__(self, handle: _FakeHandle) -> None:
        self._handle = handle

    async def delete_assembly(self, *, agent_id: str) -> None:
        result = await self._handle.delete_assembly(agent_id)
        if not result.get("success"):
            raise RuntimeError(str(result.get("error") or "delete rejected"))


class _FakePort:
    """只暴露删除路径用到的 ``agents`` 能力面。"""

    def __init__(self, handle: _FakeHandle) -> None:
        self.agents = _FakeDeleteAgents(handle)


class _FakeTransport:
    """cluster 未挂载也提供端口：删除必须走 CorePort 而不是 handle 分支。"""

    def __init__(self, handle: _FakeHandle | None) -> None:
        self._handle = handle

    def remember_locator(self, project_id: str, locator: str) -> None:
        return None

    def port_for(self, project_id: str) -> _FakePort:
        assert self._handle is not None
        return _FakePort(self._handle)

    def has_cluster(self, cluster_id: str) -> bool:
        return self._handle is not None

    def get_handle(self, cluster_id: str) -> _FakeHandle:
        assert self._handle is not None
        return self._handle


class _FakeStore:
    """内存 ProjectStore：只实现 remove 路径用到的 get/update。"""

    def __init__(self, record: ProjectRecord) -> None:
        self.record = record
        self.update_calls = 0

    async def get(self, project_id: str, include_archived: bool = False) -> ProjectRecord | None:
        return self.record if project_id == self.record.project_id else None

    async def update(
        self,
        project_id: str,
        expected_version: int,
        mutator: Any,
    ) -> ProjectRecord:
        assert expected_version == self.record.version
        self.update_calls += 1
        updated = mutator(self.record)
        self.record = updated.model_copy(update={"version": updated.version + 1})
        return self.record


def _record() -> ProjectRecord:
    agent = AgentRecord(
        name=AGENT_NAME,
        agent_id=AGENT_ID,
        desired_state="running",
        runtime_status="failed",
        last_error="model_configuration_invalid",
    )
    return make_project_record(
        name="demo",
        project_root_locator="file:///tmp/demo",
    ).model_copy(update={"agents": [agent]})


def _remove_payload(record: ProjectRecord) -> dict[str, Any]:
    return {
        "project_id": record.project_id,
        "agent_id": AGENT_ID,
        "agent_name": AGENT_NAME,
        "expected_version": record.version,
    }


def _manager(
    record: ProjectRecord,
    *,
    busy: bool = False,
    delete_result: dict[str, Any] | None = None,
    raise_exc: Exception | None = None,
    room_store: RoomStore | None = None,
    events: list[tuple[str, dict[str, Any]]] | None = None,
) -> tuple[ProjectManager, _FakeStore, _FakeHandle]:
    handle = _FakeHandle(
        delete_result,
        raise_exc=raise_exc,
        busy=busy,
        project_id=record.project_id,
    )

    async def on_event(event_type: str, payload: dict[str, Any]) -> None:
        if events is not None:
            events.append((event_type, payload))

    store = _FakeStore(record)
    manager = ProjectManager(
        store=store,  # type: ignore[arg-type]
        workspace_mgr=WorkspaceManager(root_path="."),
        task_mgr=None,  # type: ignore[arg-type]
        cluster_registry=_FakeTransport(handle),  # type: ignore[arg-type]
        on_event=on_event if events is not None else None,
    )
    if room_store is not None:
        manager.register_scoped_resource(room_store, room_store=True)
    return manager, store, handle


async def _room_store(tmp_path: Path) -> RoomStore:
    store = RoomStore(tmp_path / "rooms.db")
    await store.start()
    return store


async def _seed_room(
    store: RoomStore,
    *,
    project_id: str,
    name: str,
    members: list[Any],
) -> RoomRecord:
    room = make_room_record(project_id=project_id, name=name).model_copy(
        update={"members": members}
    )
    await store.upsert(room)
    return room


async def test_remove_agent_accepts_absent_instance() -> None:
    """快照/进程都不存在（``delete_assembly`` 幂等成功）→ 删定义成功。"""
    record = _record()
    manager, store, handle = _manager(
        record, delete_result={"success": True, "data": {"deleted": False, "stopped": False}}
    )

    result = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert result["success"] is True, result
    assert store.update_calls == 3
    assert store.record.agents == []
    assert handle.delete_calls == [AGENT_ID]


async def test_remove_agent_accepts_raised_port_api_error() -> None:
    """端口实现直接抛 ``ApiError('NOT_FOUND: ... is not online')`` 同样视为已终止。"""
    record = _record()
    manager, store, handle = _manager(
        record,
        raise_exc=ApiError(
            Problem.make(
                ProblemCode.NOT_FOUND,
                capability="agents.delete",
                detail=f"agent '{AGENT_ID}' is not online",
            )
        ),
    )

    result = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert result["success"] is True, result
    assert store.update_calls == 3
    assert store.record.agents == []


async def test_remove_agent_keeps_definition_on_real_terminate_failure() -> None:
    """真正的终止失败仍拒绝删除，定义保留。"""
    record = _record()
    manager, store, handle = _manager(
        record, delete_result={"success": False, "error": "supervisor unavailable"}
    )

    result = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert result["success"] is False, result
    assert result["error"] == "agent_terminate_failed"
    assert result["error_detail"] == "supervisor unavailable"
    assert store.update_calls == 2
    # 定义保留，但显式标记为删除中：不可被当作正常 Agent 拉起。
    kept = store.record.agents[0]
    assert kept.agent_id == AGENT_ID
    assert kept.desired_state == "stopped"
    assert kept.runtime_status == "failed"
    assert kept.last_error == "agent_deletion_pending"
    progress = store.record.find_deletion(agent_id=AGENT_ID)
    assert progress is not None
    assert progress.stage == "core_cleanup"
    assert progress.error == "supervisor unavailable"


async def test_remove_agent_rejects_busy_agent() -> None:
    """``runtime.busy=true`` → 拒绝删除，不 terminate、不写 Project 记录。"""
    record = _record()
    manager, store, handle = _manager(record, busy=True)

    result = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert result["success"] is False, result
    assert result["error"] == "agent_busy"
    assert "processing messages" in result["error_detail"]
    assert store.update_calls == 0
    assert handle.delete_calls == []
    assert [agent.agent_id for agent in store.record.agents] == [AGENT_ID]
    assert handle.runtime_calls == [AGENT_ID]


async def test_remove_agent_when_not_busy_deletes_and_terminates() -> None:
    """``runtime.busy=false`` → 正常删除并 terminate 运行侧。"""
    record = _record()
    manager, store, handle = _manager(record, busy=False)

    result = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert result["success"] is True, result
    assert store.update_calls == 3
    assert store.record.agents == []
    assert handle.runtime_calls == [AGENT_ID]
    assert handle.delete_calls == [AGENT_ID]


async def test_remove_agent_purges_room_members_and_emits_left(tmp_path: Path) -> None:
    """删除后清目标 Room 内该 Agent 成员，其余成员与其他 Room 不动，并发 left 事件。"""
    record = _record()
    room_store = await _room_store(tmp_path)
    try:
        target_room = await _seed_room(
            room_store,
            project_id=record.project_id,
            name="architecture",
            members=[
                make_room_member(AGENT_ID, RoomSubjectType.AGENT, AGENT_NAME),
                make_room_member("c" * 32, RoomSubjectType.AGENT, "tester"),
                make_room_member("human:yuki", RoomSubjectType.HUMAN, "yuki"),
            ],
        )
        other_room = await _seed_room(
            room_store,
            project_id=record.project_id,
            name="frontend",
            members=[
                make_room_member(OTHER_AGENT_ID, RoomSubjectType.AGENT, ""),
                make_room_member("human:kai", RoomSubjectType.HUMAN, "kai"),
            ],
        )
        events: list[tuple[str, dict[str, Any]]] = []
        manager, _store, _handle = _manager(record, room_store=room_store, events=events)

        result = await manager.handle_command("project_remove_agent", _remove_payload(record))

        assert result["success"] is True, result
        purged = await room_store.get(target_room.room_id)
        assert purged is not None
        assert [member.subject for member in purged.members] == ["c" * 32, "human:yuki"]
        assert [member.subject_name for member in purged.members] == ["tester", "yuki"]
        assert purged.version == target_room.version + 1

        untouched = await room_store.get(other_room.room_id)
        assert untouched is not None
        assert [member.subject for member in untouched.members] == [
            OTHER_AGENT_ID,
            "human:kai",
        ]
        assert untouched.version == other_room.version

        left_events = [payload for event, payload in events if event == "room_member_left"]
        assert len(left_events) == 1
        payload = left_events[0]
        assert set(payload) == {"room", "subject"}
        assert payload["subject"] == AGENT_ID
        assert payload["room"]["room_id"] == target_room.room_id
        assert AGENT_ID not in [member["subject"] for member in payload["room"]["members"]]
    finally:
        await room_store.stop()


async def test_remove_agent_keeps_room_logs(tmp_path: Path) -> None:
    """清成员只 update Room；Room 日志（append-only 链）条数不变。"""
    record = _record()
    room_store = await _room_store(tmp_path)
    try:
        room = await _seed_room(
            room_store,
            project_id=record.project_id,
            name="architecture",
            members=[
                make_room_member(AGENT_ID, RoomSubjectType.AGENT, AGENT_NAME),
                make_room_member("human:yuki", RoomSubjectType.HUMAN, "yuki"),
            ],
        )
        for text in ("first", "second"):
            await room_store.append_log(
                room.room_id,
                lambda seq, content=text: make_room_log_record(
                    room_id=room.room_id,
                    seq=seq,
                    author="human:yuki",
                    author_type=RoomSubjectType.HUMAN,
                    data={"message": content},
                ),
            )
        assert await room_store.count_logs(room.room_id) == 2
        manager, _store, _handle = _manager(record, room_store=room_store)

        result = await manager.handle_command("project_remove_agent", _remove_payload(record))

        assert result["success"] is True, result
        assert await room_store.count_logs(room.room_id) == 2
        after = await room_store.get(room.room_id)
        assert after is not None
        assert [member.subject for member in after.members] == ["human:yuki"]
    finally:
        await room_store.stop()


async def test_remove_agent_without_room_store_still_deletes() -> None:
    """reduced profile（无 RoomUnit）下 ``_room_store`` 为 None，删除仍成功。"""
    record = _record()
    manager, store, handle = _manager(record)

    assert manager._room_store is None
    result = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert result["success"] is True, result
    assert store.update_calls == 3
    assert handle.delete_calls == [AGENT_ID]


async def test_remove_agent_purges_members_joined_by_name(tmp_path: Path) -> None:
    """兼容以名字登记的旧成员，显示名相同的其他稳定 ID 保留。"""
    record = _record()
    room_store = await _room_store(tmp_path)
    try:
        room = await _seed_room(
            room_store,
            project_id=record.project_id,
            name="by-name",
            members=[
                make_room_member(AGENT_NAME, RoomSubjectType.AGENT, ""),
                make_room_member("d" * 32, RoomSubjectType.AGENT, AGENT_NAME),
                make_room_member("human:yuki", RoomSubjectType.HUMAN, "yuki"),
            ],
        )
        events: list[tuple[str, dict[str, Any]]] = []
        manager, _store, _handle = _manager(record, room_store=room_store, events=events)

        result = await manager.handle_command("project_remove_agent", _remove_payload(record))

        assert result["success"] is True, result
        after = await room_store.get(room.room_id)
        assert after is not None
        assert [member.subject for member in after.members] == ["d" * 32, "human:yuki"]
        left_subjects = sorted(
            payload["subject"] for event, payload in events if event == "room_member_left"
        )
        assert left_subjects == [AGENT_NAME]
    finally:
        await room_store.stop()


async def test_remove_agent_purges_archived_room_members(tmp_path: Path) -> None:
    """归档 Room 的成员同样是现在时：成员清掉，Room 状态与日志语义不变。"""
    record = _record()
    room_store = await _room_store(tmp_path)
    try:
        archived_room = make_room_record(project_id=record.project_id, name="archived").model_copy(
            update={
                "members": [
                    make_room_member(AGENT_ID, RoomSubjectType.AGENT, AGENT_NAME),
                    make_room_member("human:yuki", RoomSubjectType.HUMAN, "yuki"),
                ],
                "status": RoomStatus.ARCHIVED,
                "archived_at": "2026-11-01T00:00:00+00:00",
            }
        )
        await room_store.upsert(archived_room)
        events: list[tuple[str, dict[str, Any]]] = []
        manager, _store, _handle = _manager(record, room_store=room_store, events=events)

        result = await manager.handle_command("project_remove_agent", _remove_payload(record))

        assert result["success"] is True, result
        after = await room_store.get(archived_room.room_id)
        assert after is not None
        assert [member.subject for member in after.members] == ["human:yuki"]
        assert after.status == archived_room.status
        assert after.version == archived_room.version + 1
        assert [payload["subject"] for event, payload in events if event == "room_member_left"] == [
            AGENT_ID
        ]
    finally:
        await room_store.stop()


def test_is_terminate_absent_recognizes_both_shapes() -> None:
    """稳定码（旧命令面）与 ApiError 文本（端口面）都算已终止。"""
    assert _is_terminate_absent("agent_not_found") is True
    assert _is_terminate_absent("agent_identity_mismatch") is True
    assert _is_terminate_absent(f"NOT_FOUND: agent '{AGENT_ID}' is not online") is True
    assert _is_terminate_absent("not_found: agent x") is True
    assert _is_terminate_absent("supervisor unavailable") is False
    assert _is_terminate_absent("") is False


async def test_remove_agent_retries_after_core_cleanup_failure() -> None:
    """Core 清理失败保留记录；同一 DELETE（旧版本号）重试可续做并成功。"""
    record = _record()
    manager, store, handle = _manager(
        record, delete_result={"success": False, "error": "core cleanup blocked"}
    )

    first = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert first["success"] is False, first
    assert first["error"] == "agent_terminate_failed"
    assert first["error_detail"] == "core cleanup blocked"
    assert store.record.agents[0].agent_id == AGENT_ID
    progress = store.record.find_deletion(agent_id=AGENT_ID)
    assert progress is not None
    assert progress.stage == "core_cleanup"

    handle._delete_result = {"success": True, "data": {}}
    # 故意带第一次请求里的旧版本号：重试从进度续做，不因版本推进而拒绝。
    second = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert second["success"] is True, second
    assert store.record.agents == []
    assert len(handle.delete_calls) == 2
    completed = store.record.find_deletion(agent_id=AGENT_ID)
    assert completed is not None
    assert completed.stage == "completed"


async def test_delete_progress_survives_interruption_in_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _record()
    path = tmp_path / "projects.sqlite3"
    handle = _FakeHandle(project_id=record.project_id)

    def manager(store: ProjectStore) -> ProjectManager:
        return ProjectManager(
            store=store,
            workspace_mgr=WorkspaceManager(root_path="."),
            task_mgr=None,  # type: ignore[arg-type]
            cluster_registry=_FakeTransport(handle),  # type: ignore[arg-type]
        )

    store = ProjectStore(path)
    await store.start()
    try:
        await store.upsert(record)
        delete = handle.delete_assembly

        async def interrupt(agent_id: str) -> dict[str, Any]:
            await delete(agent_id)
            raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(handle, "delete_assembly", interrupt)
            with pytest.raises(asyncio.CancelledError):
                await manager(store).handle_command("project_remove_agent", _remove_payload(record))
    finally:
        await store.stop()

    store = ProjectStore(path)
    await store.start()
    try:
        saved = await store.get(record.project_id)
        assert saved is not None and saved.version > record.version
        assert saved.agents[0].desired_state == "stopped"
        progress = saved.find_deletion(agent_id=AGENT_ID)
        assert progress is not None and progress.stage == "core_cleanup"
        result = await manager(store).handle_command(
            "project_remove_agent", _remove_payload(record)
        )
        assert result["success"], result
        assert result["data"]["project"]["agents"] == []
        assert handle.delete_calls == [AGENT_ID, AGENT_ID]
    finally:
        await store.stop()


@pytest.mark.parametrize("operation", ["list", "update", "conflict"])
async def test_delete_retries_room_failure_without_repeating_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    record = _record()
    rooms = await _room_store(tmp_path)
    try:
        room = await _seed_room(
            rooms,
            project_id=record.project_id,
            name="cleanup",
            members=[make_room_member(AGENT_ID, RoomSubjectType.AGENT, AGENT_NAME)],
        )
        events: list[tuple[str, dict[str, Any]]] = []
        manager, store, handle = _manager(record, room_store=rooms, events=events)
        payload = _remove_payload(record)
        human = make_room_member("human:new", RoomSubjectType.HUMAN)
        update = rooms.update

        async def concurrent_join(room_id, *, expected_version, mutator):
            await update(
                room_id,
                expected_version=None,
                mutator=lambda current: current.model_copy(
                    update={"members": [*current.members, human]}
                ),
            )
            return await update(room_id, expected_version=expected_version, mutator=mutator)

        with monkeypatch.context() as patch:
            if operation == "conflict":
                patch.setattr(rooms, "update", concurrent_join)
            else:
                patch.setattr(rooms, operation, AsyncMock(side_effect=OSError("Room unavailable")))
            first = await manager.handle_command("project_remove_agent", payload)
        assert first["success"] is False and first["error"] == "agent_room_cleanup_failed"
        progress = store.record.find_deletion(agent_id=AGENT_ID)
        assert progress is not None and progress.stage == "local_cleanup"
        expected_error = "modified:" if operation == "conflict" else "Room unavailable"
        assert expected_error in progress.error
        assert store.record.agents[0].agent_id == AGENT_ID
        assert not events
        room_manager = RoomManager(rooms, guard_agent_join=manager.guard_room_agent)
        join = await room_manager.handle_command(
            "room_join", {"room_id": room.room_id, "subject": AGENT_ID, "subject_type": "agent"}
        )
        assert join["success"] is False and join["error"] == "agent_project_mismatch"

        second = await manager.handle_command("project_remove_agent", payload)
        assert second["success"], second
        after = await rooms.get(room.room_id)
        assert after is not None
        assert after.members == ([human] if operation == "conflict" else [])
        assert store.record.agents == []
        completed = store.record.find_deletion(agent_id=AGENT_ID)
        assert completed is not None and completed.stage == "completed" and not completed.error
        assert handle.delete_calls == [AGENT_ID]
        assert [event for event, _ in events] == ["room_member_left", "project_agent_removed"]
    finally:
        await rooms.stop()


async def test_old_delete_retry_preserves_same_name_replacement(tmp_path: Path) -> None:
    """兼容旧版本已先移除项目记录、随后同名重建的 local_cleanup。"""
    original = _record()
    record = original.model_copy(
        update={
            "agents": [original.agents[0].model_copy(update={"agent_id": OTHER_AGENT_ID})],
            "deletions": [
                AgentDeletionState(agent_id=AGENT_ID, name=AGENT_NAME, stage="local_cleanup")
            ],
        }
    )
    rooms = await _room_store(tmp_path)
    try:
        room = await _seed_room(
            rooms,
            project_id=record.project_id,
            name="same-name",
            members=[
                make_room_member(AGENT_ID, RoomSubjectType.AGENT, AGENT_NAME),
                make_room_member(OTHER_AGENT_ID, RoomSubjectType.AGENT, AGENT_NAME),
                make_room_member(AGENT_NAME, RoomSubjectType.AGENT),
            ],
        )
        manager, store, handle = _manager(record, room_store=rooms)
        result = await manager.handle_command("project_remove_agent", _remove_payload(original))
        assert result["success"], result
        after = await rooms.get(room.room_id)
        assert after is not None
        assert [member.subject for member in after.members] == [OTHER_AGENT_ID, AGENT_NAME]
        assert [agent.agent_id for agent in store.record.agents] == [OTHER_AGENT_ID]
        assert handle.delete_calls == []
    finally:
        await rooms.stop()


async def test_remove_agent_repeat_delete_returns_success() -> None:
    """同一 Agent 重复删除返回稳定成功，且不再调用 Core。"""
    record = _record()
    manager, store, handle = _manager(record)

    first = await manager.handle_command("project_remove_agent", _remove_payload(record))
    second = await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert first["success"] is True, first
    assert second["success"] is True, second
    assert second["data"]["agent_id"] == AGENT_ID
    assert store.record.agents == []
    assert handle.delete_calls == [AGENT_ID]


async def test_remove_agent_pending_deletion_blocks_entity_start() -> None:
    """删除中的稳定 ID 不允许 Subject 侧拉起，避免绕过 Core 的拦截。"""
    record = _record().model_copy(
        update={
            "deletions": [
                AgentDeletionState(
                    agent_id=AGENT_ID,
                    name=AGENT_NAME,
                    stage="core_cleanup",
                    error="core cleanup blocked",
                )
            ]
        }
    )
    manager, _store, handle = _manager(record)

    with pytest.raises(StableError) as error:
        await manager.agents.execute(
            AgentEntityPayload.model_validate(
                {
                    "project_id": record.project_id,
                    "agent_id": AGENT_ID,
                    "operation": {"type": "start"},
                }
            )
        )

    assert error.value.code == "agent_not_found"
    assert handle.delete_calls == []
    assert handle.runtime_calls == []


async def test_cold_project_delete_cleans_core_without_mounting(tmp_path: Path) -> None:
    """无 cluster 的冷项目：删除经 Core 离线实现清关系库与实例库，不挂载运行单元。"""
    record = _record()
    project_id = record.project_id
    relations_path = tmp_path / "abilities.sqlite3"
    instances_path = tmp_path / "instances.sqlite3"
    chain_path = tmp_path / "action-chains.sqlite3"
    actor = AccessIdentity(project_id, "deployment", None, operator=True)
    relations = await AbilityAccessStore.open(
        relations_path,
        project_id,
        operators=frozenset({"deployment"}),
        runs=lambda _: None,
    )
    try:
        await relations.ensure_agent(actor, AGENT_ID)
        await relations.reset_permission_policy(actor, AGENT_ID, 0)
    finally:
        await relations.close()
    instances = AgentInstanceStore(instances_path)
    await instances.start()
    try:
        await instances.save(agent_id=AGENT_ID, name=AGENT_NAME, config={})
    finally:
        await instances.close()

    mounted: list[str] = []

    def no_core(*_args: Any, **_kwargs: Any) -> None:
        mounted.append("core")
        raise AssertionError("cold delete must not mount Core")

    def factory(project_id: str) -> Any:
        return build_core_port(
            scope_id=project_id,
            db_path=str(chain_path),
            ability_db_path=str(relations_path),
            config_factory=lambda: CoreUnitConfig(
                project_id=project_id, agent_instances_path=str(instances_path)
            ),
            unit_factory=no_core,
        )

    ports = CorePorts(factory)
    transport = PortClusterTransport(ports)
    store = _FakeStore(record)
    manager = ProjectManager(
        store=store,  # type: ignore[arg-type]
        workspace_mgr=WorkspaceManager(root_path="."),
        task_mgr=None,  # type: ignore[arg-type]
        cluster_registry=transport,  # type: ignore[arg-type]
    )
    try:
        assert transport.has_cluster(project_id) is False
        result = await manager.handle_command("project_remove_agent", _remove_payload(record))
    finally:
        await ports.aclose()

    assert result["success"] is True, result
    assert mounted == []
    assert store.record.agents == []
    with closing(sqlite3.connect(relations_path)) as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM ability_agents WHERE scope=?", (project_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM permission_policies WHERE scope=?", (project_id,)
            ).fetchone()[0]
            == 0
        )
        assert db.execute(
            "SELECT 1 FROM ability_retired_agents WHERE scope=? AND agent=?",
            (project_id, AGENT_ID),
        ).fetchone()
    with closing(sqlite3.connect(instances_path)) as db:
        assert (
            db.execute("SELECT 1 FROM agent_instances WHERE agent_id=?", (AGENT_ID,)).fetchone()
            is None
        )


async def test_online_delete_through_subject_retires_id_and_keeps_history(tmp_path: Path) -> None:
    record = _record()
    chain = tmp_path / "action-chains.sqlite3"
    instances = tmp_path / "agents.sqlite3"
    spec = AgentAssemblySpec.model_validate(
        {
            "name": AGENT_NAME,
            "config": {
                "model": {"endpoint_name": "test"},
                "prompt": {"system_prompt": "Test agent"},
                "limits": {"max_iterations": 1, "communication_timeout": 10},
            },
            "members": [{"member": "ghrah.core.session_info"}],
        }
    )

    def no_model(_config: Any) -> Any:
        pytest.fail("删除测试不应请求模型")

    def factory(project_id: str) -> Any:
        return build_core_port(
            scope_id=project_id,
            db_path=str(chain),
            config_factory=lambda: CoreUnitConfig(
                project_id=project_id,
                workspace_root=str(tmp_path),
                agent_instances_path=str(instances),
                ability_grant_policy=GrantPolicy(),
                llm_factory=no_model,
            ),
        )

    ports = CorePorts(factory)
    transport = PortClusterTransport(ports)
    rooms = await _room_store(tmp_path)
    try:
        handle = await transport.ensure_cluster(
            record.project_id,
            project_id=record.project_id,
            project_root_locator=record.project_root_locator,
        )
        port = transport.port_for(record.project_id)
        created = await handle.create_assembly(spec)
        agent_id = created.agent_id
        assert (await port.agents.runtime(agent_id=agent_id)).availability == "online"
        assert (
            await port.agents.update_config(
                agent_id=agent_id,
                change=AgentConfigPatch.model_validate(
                    {"kind": "permission.reset", "expected_revision": 0}
                ),
            )
        ).revision == 1
        room = await _seed_room(
            rooms,
            project_id=record.project_id,
            name="online",
            members=[make_room_member(agent_id, RoomSubjectType.AGENT, AGENT_NAME)],
        )
        store = _FakeStore(
            record.model_copy(update={"agents": [AgentRecord(name=AGENT_NAME, agent_id=agent_id)]})
        )
        manager = ProjectManager(
            store=store,  # type: ignore[arg-type]
            workspace_mgr=WorkspaceManager(root_path="."),
            task_mgr=None,  # type: ignore[arg-type]
            cluster_registry=transport,  # type: ignore[arg-type]
        )
        manager.register_scoped_resource(rooms, room_store=True)
        deleted = await manager.handle_command(
            "project_remove_agent", {**_remove_payload(record), "agent_id": agent_id}
        )
        assert deleted["success"], deleted
        assert store.record.agents == []
        assert (await port.agents.runtime(agent_id=agent_id)).availability == "offline"
        prior = await port.sessions.catalog(agent_id=agent_id)
        assert prior.sessions
        after = await rooms.get(room.room_id)
        assert after is not None and after.members == []
        with closing(sqlite3.connect(chain)) as db:
            assert db.execute(
                "SELECT 1 FROM ability_retired_agents WHERE scope=? AND agent=?",
                (record.project_id, agent_id),
            ).fetchone()
            assert (
                db.execute(
                    "SELECT 1 FROM permission_policies WHERE scope=? AND agent=?",
                    (record.project_id, agent_id),
                ).fetchone()
                is None
            )

        replacement = await handle.create_assembly(spec)
        assert replacement.agent_id != agent_id
        view = await port.agents.config(agent_id=replacement.agent_id)
        assert view.permission.saved_policy is not None
        assert view.permission.saved_policy.revision == 0
        assert view.state.active_session_id != prior.active_session_id
    finally:
        await rooms.stop()
        await ports.aclose()


async def test_remove_agent_progress_stays_out_of_wire() -> None:
    """删除进度只落项目库，不扩 ``ProjectInfoPayload`` 的 wire 形状。"""
    record = _record()
    manager, store, handle = _manager(
        record, delete_result={"success": False, "error": "core cleanup blocked"}
    )

    await manager.handle_command("project_remove_agent", _remove_payload(record))

    assert store.record.deletions
    assert "deletions" not in store.record.to_wire()
