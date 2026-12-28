# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹门面：薄转调轨迹目录服务。"""

from __future__ import annotations

from ghrah_evolution.entity.inputs import CatalogTrajectoriesInput
from ghrah_evolution.entity.results import CatalogTrajectoriesVO
from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.outcome import NO_EFFECT, ActionOutcome, CallContext
from ghrah_evolution.routing.routes import RouteSpec
from ghrah_evolution.service.trajectory_service import TrajectoryService

__all__ = ["TrajectoryFacade"]


class TrajectoryFacade:
    """轨迹目录能力的薄门面。"""

    def __init__(self, service: TrajectoryService) -> None:
        self._service = service

    def routes(self) -> tuple[RouteSpec, ...]:
        """本门面负责的路由行。"""
        return (
            RouteSpec(
                Action.CATALOG_TRAJECTORIES,
                CatalogTrajectoriesInput,
                self.catalog_trajectories,
            ),
        )

    async def catalog_trajectories(
        self, context: CallContext, arguments: CatalogTrajectoriesInput
    ) -> ActionOutcome:
        """分页返回可选择的轨迹目录。"""
        del context
        items = await self._service.list_trajectories(
            limit=arguments.limit, offset=arguments.offset
        )
        return ActionOutcome(CatalogTrajectoriesVO(items=items), NO_EFFECT)
