# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹目录用例契约：端口注入、缓存、分页与无 ability 扫描。"""

from __future__ import annotations

from pathlib import Path

import pytest
from ghrah_evolution.adapters.subject_source import SubjectTrajectorySource
from ghrah_evolution.entity.inputs import TrajectorySelection
from ghrah_evolution.ports.trajectory_source import (
    CatalogError,
    ResolvedTrajectory,
    TrajectoryListing,
)
from ghrah_evolution.service.trajectory_service import TrajectoryService


def _listing(index: int) -> TrajectoryListing:
    return TrajectoryListing(
        session_id=f"s{index}",
        project_id=f"p{index}",
        project_name=f"项目{index}",
        branch_id="b1",
        title=f"标题{index}",
        node_count=index,
        started_at="2026-11-26T00:00:00Z",
        updated_at="2026-11-26T00:00:01Z",
        ability_names=("load_skill",),
        source_db="<observer>",
    )


class _FakeSource:
    def __init__(self) -> None:
        self.list_calls = 0
        self.items = tuple(_listing(index) for index in (1, 2, 3))

    async def list(self) -> tuple[TrajectoryListing, ...]:
        self.list_calls += 1
        return self.items

    async def resolve(
        self,
        *,
        selections: tuple[TrajectorySelection, ...],
        session_ids: tuple[str, ...],
    ) -> tuple[ResolvedTrajectory, ...]:
        del session_ids
        return tuple(
            ResolvedTrajectory(
                project_id=item.project_id,
                session_id=item.session_id,
                source_db=Path(f"/tmp/{item.session_id}.sqlite3"),
            )
            for item in (self._find(selection.session_id) for selection in selections)
        )

    def _find(self, session_id: str) -> TrajectoryListing:
        for item in self.items:
            if item.session_id == session_id:
                return item
        raise CatalogError(f"轨迹不存在: {session_id}")


async def test_service_pages_and_caches_listing() -> None:
    source = _FakeSource()
    now = [0.0]
    service = TrajectoryService(source, ttl=10.0, clock=lambda: now[0])
    first = await service.list_trajectories(limit=2, offset=1)
    assert [item.session_id for item in first] == ["s2", "s3"]
    assert first[0].node_count == 2
    assert first[0].ability_names == ("load_skill",)
    again = await service.list_trajectories(limit=10, offset=0)
    assert [item.session_id for item in again] == ["s1", "s2", "s3"]
    assert source.list_calls == 1
    now[0] = 10.5
    await service.list_trajectories()
    assert source.list_calls == 2


async def test_service_clamps_paging_bounds() -> None:
    service = TrajectoryService(_FakeSource())
    assert len(await service.list_trajectories(limit=0, offset=-5)) == 1
    assert [item.session_id for item in await service.list_trajectories(limit=999, offset=2)] == [
        "s3"
    ]


async def test_service_resolves_selections_through_source() -> None:
    service = TrajectoryService(_FakeSource())
    resolved = await service.resolve(
        selections=(TrajectorySelection(project_id="p2", session_id="s2"),),
        session_ids=(),
    )
    assert resolved == (
        ResolvedTrajectory(project_id="p2", session_id="s2", source_db=Path("/tmp/s2.sqlite3")),
    )


async def test_service_requires_a_selection() -> None:
    with pytest.raises(CatalogError, match="至少选择一条轨迹链"):
        await TrajectoryService(_FakeSource()).resolve(selections=(), session_ids=())


async def test_subject_source_requires_kernel_caller(tmp_path: Path) -> None:
    source = SubjectTrajectorySource(lambda: None, snapshot_root=tmp_path)
    with pytest.raises(CatalogError, match="轨迹目录需要内核调用端点"):
        await source.list()
    with pytest.raises(CatalogError, match="轨迹目录需要内核调用端点"):
        await source.resolve(
            selections=(TrajectorySelection(project_id="p1", session_id="s1"),),
            session_ids=(),
        )


def test_services_expose_no_ability_discovery() -> None:
    """ability 由请求携带；Evolution 的轨迹服务与来源不再持有能力发现入口。"""
    source = _FakeSource()
    service = TrajectoryService(source)
    for target in (source, service):
        assert not hasattr(target, "list_abilities")
        assert not hasattr(target, "resolve_ability")
        assert not hasattr(target, "scan_abilities")
