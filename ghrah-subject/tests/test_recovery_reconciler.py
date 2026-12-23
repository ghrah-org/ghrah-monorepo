# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""ReconciliationService 的优先级 / 并发 / 按需恢复测试。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from ghrah.subject.config import RecoveryConfig
from ghrah.subject.project.entities import AgentEntityManager
from ghrah.subject.project.models import AgentRecord, ProjectRecord, make_project_record
from ghrah.subject.recovery.reconciler import ReconciliationService


def _project(name: str, *, minutes_ago: int) -> ProjectRecord:
    record = make_project_record(name=name)
    now = datetime.now(UTC)
    agents = [
        AgentRecord(
            agent_id=f"{name}-agent",
            project_id=record.project_id,
            name=f"{name}-agent",
            desired_state="running",
        )
    ]
    return record.model_copy(
        update={
            "agents": agents,
            "updated_at": now - timedelta(minutes=minutes_ago),
        }
    )


class _FakeDesiredStore:
    def __init__(self) -> None:
        self.saved: list[Any] = []

    async def start(self) -> None:
        return None

    async def save(self, record: Any) -> None:
        self.saved.append(record)


class _FakeWorkspaceManager:
    def list_records(self) -> list[Any]:
        return []


class _FakeTaskStore:
    async def reassign_project_id(self, *args: Any, **kwargs: Any) -> int:
        return 0


class _FakeHandle:
    is_connected = True

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id

    async def list_agents(self, project_id: str | None = None) -> list[dict[str, Any]]:
        return []


class _FakeClusterRegistry:
    def __init__(self) -> None:
        self._handles: dict[str, _FakeHandle] = {}

    async def ensure_cluster(
        self, cluster_id: str, *, project_id: str, project_root_locator: str
    ) -> _FakeHandle:
        handle = self._handles.setdefault(cluster_id, _FakeHandle(project_id))
        return handle

    def get_handle(self, cluster_id: str) -> _FakeHandle:
        try:
            return self._handles[cluster_id]
        except KeyError as exc:
            raise KeyError(cluster_id) from exc


class _FakeProjectManager:
    def __init__(self, projects: list[ProjectRecord], *, delay: float = 0.0) -> None:
        self._projects = {project.project_id: project for project in projects}
        self._delay = delay
        self.restored: list[str] = []
        self.active = 0
        self.max_active = 0
        self.pending: set[tuple[str, str]] = set()

    async def handle_command(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        if command == "project_list":
            return {
                "success": True,
                "data": {"projects": [project.to_wire() for project in self._projects.values()]},
            }
        if command == "project_get":
            project = self._projects.get(str(payload.get("project_id") or ""))
            if project is None:
                return {"success": False, "error": "project not found"}
            return {"success": True, "data": {"project": project.to_wire()}}
        return {"success": False, "error": f"unknown command: {command}"}

    async def restore_agent_if_desired(
        self, project_id: str, agent_id: str, agent_name: str
    ) -> tuple[str | None, str | None]:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
            self.restored.append(project_id)
            return "resumed", None
        finally:
            self.active -= 1

    def mark_recovery_pending(self, project_id: str, agent_keys: list[str]) -> None:
        for key in agent_keys:
            self.pending.add((project_id, key))

    def clear_recovery_pending(self, project_id: str, agent_key: str | None = None) -> None:
        if agent_key is None:
            self.pending = {item for item in self.pending if item[0] != project_id}
            return
        self.pending.discard((project_id, agent_key))

    def is_recovery_pending(self, project_id: str, agent_key: str) -> bool:
        return (project_id, agent_key) in self.pending


def _service(
    projects: list[ProjectRecord], *, delay: float = 0.0, concurrency: int = 4
) -> tuple[ReconciliationService, _FakeProjectManager, _FakeDesiredStore]:
    manager = _FakeProjectManager(projects, delay=delay)
    desired = _FakeDesiredStore()
    service = ReconciliationService(
        desired,  # type: ignore[arg-type]
        manager,  # type: ignore[arg-type]
        _FakeWorkspaceManager(),  # type: ignore[arg-type]
        _FakeTaskStore(),  # type: ignore[arg-type]
        _FakeClusterRegistry(),  # type: ignore[arg-type]
        subject_id="default",
        config=RecoveryConfig(
            lazy_recovery=False,
            reconcile_concurrency=concurrency,
        ),
    )
    return service, manager, desired


async def test_reconcile_restores_recent_project_first() -> None:
    old = _project("old", minutes_ago=60)
    new = _project("new", minutes_ago=1)
    service, manager, _ = _service([old, new], concurrency=1)

    report = await service.reconcile()

    assert report.success
    assert manager.restored == [new.project_id, old.project_id]
    assert manager.pending == set()


async def test_reconcile_spawns_projects_concurrently() -> None:
    projects = [_project(f"p{i}", minutes_ago=10 - i) for i in range(4)]
    service, manager, _ = _service(projects, delay=0.02, concurrency=4)

    report = await service.reconcile()

    assert report.success
    assert report.agents_spawned == 4
    assert report.agents_restored == 4
    assert report.agents_initialized == 0
    assert manager.max_active >= 2
    assert manager.pending == set()


async def test_reconcile_light_does_not_spawn_and_marks_nothing() -> None:
    projects = [_project("p1", minutes_ago=5), _project("p2", minutes_ago=1)]
    service, manager, _ = _service(projects)

    report = await service.reconcile_light()

    assert report.success
    assert report.projects_reconciled == 2
    assert manager.restored == []
    assert manager.pending == set()


async def test_reconcile_project_only_recovers_target_project() -> None:
    target = _project("target", minutes_ago=30)
    other = _project("other", minutes_ago=1)
    service, manager, _ = _service([target, other])

    report = await service.reconcile_project(target.project_id)

    assert report.success
    assert manager.restored == [target.project_id]
    assert manager.pending == set()


class _EmptyClusterRegistry:
    def get_handle(self, cluster_id: str) -> Any:
        raise KeyError(cluster_id)


class _FakeProjects:
    def __init__(self, *, pending: bool) -> None:
        self._cluster_transport = _EmptyClusterRegistry()
        self._pending = pending

    def is_recovery_pending(self, project_id: str, agent_key: str) -> bool:
        return self._pending


async def test_agent_runtime_reports_starting_while_recovery_pending() -> None:
    project = _project("p", minutes_ago=1)
    agent = project.agents[0]

    pending = AgentEntityManager(_FakeProjects(pending=True))  # type: ignore[arg-type]
    assert (await pending.runtime(project, agent))["availability"] == "starting"

    idle = AgentEntityManager(_FakeProjects(pending=False))  # type: ignore[arg-type]
    assert (await idle.runtime(project, agent))["availability"] == "offline"
