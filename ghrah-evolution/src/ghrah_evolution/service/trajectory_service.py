# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹目录与轨迹解析用例。"""

from __future__ import annotations

import time
from collections.abc import Callable

from ghrah_evolution.entity.inputs import TrajectorySelection
from ghrah_evolution.entity.results import TrajectoryVO
from ghrah_evolution.ports.trajectory_source import (
    CatalogError,
    ResolvedTrajectory,
    TrajectoryListing,
    TrajectorySource,
)

__all__ = ["CatalogError", "TrajectoryService"]


class TrajectoryService:
    """轨迹目录查询与选择解析；对列表结果保留 10 秒短缓存。"""

    def __init__(
        self,
        source: TrajectorySource,
        *,
        ttl: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._ttl = ttl
        self._clock = clock
        self._cache: tuple[float, tuple[TrajectoryListing, ...]] | None = None

    async def _items(self) -> tuple[TrajectoryListing, ...]:
        now = self._clock()
        cached = self._cache
        if cached is None or now - cached[0] > self._ttl:
            items = await self._source.list()
            self._cache = (now, items)
            return items
        return cached[1]

    async def list_trajectories(
        self, *, limit: int = 200, offset: int = 0
    ) -> tuple[TrajectoryVO, ...]:
        """按 offset/limit 返回目录 VO；limit 夹在 1..500。"""
        items = await self._items()
        start = max(0, offset)
        visible = items[start : start + max(1, min(limit, 500))]
        return tuple(
            TrajectoryVO(
                session_id=item.session_id,
                project_id=item.project_id,
                project_name=item.project_name,
                branch_id=item.branch_id,
                title=item.title,
                node_count=item.node_count,
                started_at=item.started_at,
                updated_at=item.updated_at,
                ability_names=item.ability_names,
                source_db=item.source_db,
            )
            for item in visible
        )

    async def resolve(
        self,
        *,
        selections: tuple[TrajectorySelection, ...],
        session_ids: tuple[str, ...],
    ) -> tuple[ResolvedTrajectory, ...]:
        """解析创建任务所选的轨迹；未做任何选择时失败。"""
        if not selections and not session_ids:
            raise CatalogError("至少选择一条轨迹链")
        return await self._source.resolve(selections=selections, session_ids=session_ids)
