# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹来源适配器：经 Subject 公开调用读取目录与轨迹快照。

已删除旧的 ProjectStore/直读 action-chain SQLite 路径；没有内核调用端点时
目录查询明确失败，不再回退到文件系统扫描。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from ghrah_evolution.adapters.snapshot import snapshot_directory
from ghrah_evolution.adapters.subject_trajectory import InterfaceError, TrajectoryInterface
from ghrah_evolution.entity.inputs import TrajectorySelection
from ghrah_evolution.ports.trajectory_source import (
    CatalogError,
    ResolvedTrajectory,
    TrajectoryListing,
)

__all__ = ["INTERFACE_SOURCE", "SubjectTrajectorySource"]

INTERFACE_SOURCE = "<observer>"


class SubjectTrajectorySource:
    """实现 ``TrajectorySource`` 端口；所有数据来自注入的 Subject 调用端点。"""

    def __init__(
        self,
        interface: Callable[[], TrajectoryInterface | None],
        *,
        snapshot_root: Path,
    ) -> None:
        self._interface = interface
        self._snapshot_root = Path(snapshot_root)

    def _require_interface(self) -> TrajectoryInterface:
        resolved = self._interface()
        if resolved is None:
            raise CatalogError("轨迹目录需要内核调用端点")
        return resolved

    async def list(self) -> tuple[TrajectoryListing, ...]:
        """列出 Subject 全部轨迹分支的展示信息。"""
        interface = self._require_interface()
        try:
            records = await interface.listing()
        except InterfaceError as exc:
            raise CatalogError(str(exc)) from exc
        return tuple(self._listing(record) for record in records)

    @staticmethod
    def _listing(record: dict[str, Any]) -> TrajectoryListing:
        return TrajectoryListing(
            session_id=str(record["session_id"]),
            project_id=str(record["project_id"]),
            project_name=str(record.get("project_name") or ""),
            branch_id=str(record["branch_id"]),
            title=str(record["title"]),
            node_count=int(record["node_count"]),
            started_at=str(record["started_at"]),
            updated_at=str(record["updated_at"]),
            ability_names=(),
            source_db=INTERFACE_SOURCE,
        )

    async def resolve(
        self,
        *,
        selections: tuple[TrajectorySelection, ...],
        session_ids: tuple[str, ...],
    ) -> tuple[ResolvedTrajectory, ...]:
        """把选择解析为新的会话快照文件。"""
        interface = self._require_interface()
        try:
            records = await interface.listing()
        except InterfaceError as exc:
            raise CatalogError(str(exc)) from exc
        listings = [(record, self._listing(record)) for record in records]
        by_key = {(item.project_id, item.session_id): (record, item) for record, item in listings}
        if selections:
            missing = [
                f"{item.project_id}/{item.session_id}"
                for item in selections
                if (item.project_id, item.session_id) not in by_key
            ]
            if missing:
                raise CatalogError(f"轨迹不存在: {', '.join(missing)}")
            keys = [(item.project_id, item.session_id) for item in selections]
        else:
            by_session: dict[str, tuple[dict[str, Any], TrajectoryListing]] = {}
            for record, item in listings:
                by_session.setdefault(item.session_id, (record, item))
            missing = [session_id for session_id in session_ids if session_id not in by_session]
            if missing:
                raise CatalogError(f"轨迹不存在: {', '.join(missing)}")
            keys = [
                (by_session[session_id][1].project_id, session_id) for session_id in session_ids
            ]
        selected = [by_key[key] for key in keys]
        directory = snapshot_directory(self._snapshot_root)
        try:
            snapshots = await interface.snapshots(directory, [record for record, _ in selected])
        except InterfaceError as exc:
            raise CatalogError(str(exc)) from exc
        return tuple(
            ResolvedTrajectory(
                project_id=item.project_id,
                session_id=item.session_id,
                source_db=snapshot.path,
            )
            for (_, item), snapshot in zip(selected, snapshots, strict=True)
        )
