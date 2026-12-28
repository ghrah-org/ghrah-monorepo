# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹来源端口：Evolution 只读消费 Subject 的公开调用。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ghrah_evolution.entity.inputs import TrajectorySelection

__all__ = ["CatalogError", "ResolvedTrajectory", "TrajectoryListing", "TrajectorySource"]


class CatalogError(ValueError):
    """轨迹目录查询或选择解析失败。"""


@dataclass(frozen=True, slots=True)
class TrajectoryListing:
    """目录中的一条轨迹分支。"""

    session_id: str
    project_id: str
    project_name: str
    branch_id: str
    title: str
    node_count: int
    started_at: str
    updated_at: str
    ability_names: tuple[str, ...]
    source_db: str


@dataclass(frozen=True, slots=True)
class ResolvedTrajectory:
    """选中轨迹解析后的快照位置。"""

    project_id: str
    session_id: str
    source_db: Path


class TrajectorySource(Protocol):
    """轨迹来源端口。"""

    async def list(self) -> tuple[TrajectoryListing, ...]:
        """列出全部可选择的轨迹分支。"""

    async def resolve(
        self,
        *,
        selections: tuple[TrajectorySelection, ...],
        session_ids: tuple[str, ...],
    ) -> tuple[ResolvedTrajectory, ...]:
        """把选择解析为可读快照；缺少选择时报 CatalogError。"""
