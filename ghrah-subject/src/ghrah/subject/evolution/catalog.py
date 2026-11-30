# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 的跨 project 目录：轨迹链与 ability 包。

轨迹只经 **Core 端口** 读取（``sessions.catalog`` + ``sessions.history``），
服务平面不打开 action-chain sqlite。project 枚举走 ProjectStore，ability 目录
来自 Subject 安装根。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ghrah.subject.project.paths import ProjectPaths

__all__ = ["CatalogError", "EvolutionCatalog", "TrajectoryItem"]


class CatalogError(ValueError):
    """目录查询或选择解析失败。"""


@dataclass(frozen=True, slots=True)
class TrajectoryItem:
    """一条可按 session 选择的轨迹链。"""

    session_id: str
    project_id: str
    project_name: str
    branch_id: str
    title: str
    node_count: int
    started_at: str
    updated_at: str
    ability_names: tuple[str, ...]
    source_db: Path


def _version_key(value: str) -> tuple[Any, ...]:
    parts: list[Any] = []
    for part in re.split(r"([0-9]+)", value):
        if not part:
            continue
        parts.append(int(part) if part.isdigit() else part.lower())
    return tuple(parts)


def _value(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


class EvolutionCatalog:
    """只读目录查询；所有链数据经 Core 端口读取。"""

    def __init__(
        self,
        *,
        project_store: Any | None = None,
        core_ports: Any | None = None,
        project_store_provider: Callable[[], Any | None] | None = None,
        core_ports_provider: Callable[[], Any | None] | None = None,
        ability_roots: tuple[Path, ...] = (),
    ) -> None:
        self._project_store = project_store
        self._core_ports = core_ports
        self._project_store_provider = project_store_provider
        self._core_ports_provider = core_ports_provider
        self._ability_roots = ability_roots

    def _dependencies(self) -> tuple[Any | None, Any | None]:
        """取 ProjectStore 与 Core 端口；显式实例优先，否则每次查询时回查。

        观测端单元先于 Core/Project 单元装配，初始化时上下文里还没有这两个
        服务；用 provider 延迟取值，避免把「装配顺序」固化成「目录不可用」。
        """

        project_store = self._project_store
        if project_store is None and self._project_store_provider is not None:
            project_store = self._project_store_provider()
        core_ports = self._core_ports
        if core_ports is None and self._core_ports_provider is not None:
            core_ports = self._core_ports_provider()
        return project_store, core_ports

    async def list_trajectories(self) -> list[TrajectoryItem]:
        project_store, core_ports = self._dependencies()
        if project_store is None or core_ports is None:
            raise CatalogError("轨迹目录需要 ProjectStore 与 Core 端口")
        records = await project_store.list(archived=False)
        items: list[TrajectoryItem] = []
        for record in records:
            try:
                port = core_ports.for_project(str(record.project_id))
                catalog = await port.sessions.trajectories()
            except Exception:
                continue
            project_root = self._project_root(record)
            for trajectory in getattr(catalog, "trajectories", []) or []:
                session_id = str(_value(trajectory, "session_id", "") or "")
                branch_id = str(_value(trajectory, "branch_id", "") or "")
                if not session_id or not branch_id:
                    continue
                items.append(
                    TrajectoryItem(
                        session_id=session_id,
                        project_id=str(record.project_id),
                        project_name=str(record.name),
                        branch_id=branch_id,
                        title=str(_value(trajectory, "title", "") or "未命名轨迹"),
                        node_count=int(_value(trajectory, "node_count", 0) or 0),
                        started_at=str(_value(trajectory, "started_at", "") or ""),
                        updated_at=str(_value(trajectory, "updated_at", "") or ""),
                        ability_names=tuple(
                            str(name)
                            for name in (_value(trajectory, "ability_names", []) or [])
                            if name
                        ),
                        source_db=project_root / "db" / "action-chains.sqlite3",
                    )
                )
        items.sort(key=lambda item: item.updated_at, reverse=True)
        return items

    async def resolve_trajectories(
        self, session_ids: tuple[str, ...]
    ) -> tuple[Path, list[TrajectoryItem]]:
        if not session_ids:
            raise CatalogError("至少选择一条轨迹链")
        all_items = await self.list_trajectories()
        by_session = {item.session_id: item for item in all_items}
        missing = [session_id for session_id in session_ids if session_id not in by_session]
        if missing:
            raise CatalogError(f"轨迹不存在: {', '.join(missing)}")
        selected = [by_session[session_id] for session_id in session_ids]
        sources = {item.source_db for item in selected}
        if len(sources) != 1:
            raise CatalogError("第一切片只支持同一 project 内的轨迹；请分项目创建")
        return sources.pop(), selected

    def list_abilities(self) -> list[dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for root in self._ability_roots:
            if not root.is_dir():
                continue
            for manifest_path in sorted(root.rglob("ability.yaml")):
                item = self._read_ability(manifest_path)
                if item is None:
                    continue
                full_name = str(item["full_name"])
                current = latest.get(full_name)
                if current is None or _version_key(str(item["version"])) > _version_key(
                    str(current["version"])
                ):
                    latest[full_name] = item
        return sorted(latest.values(), key=lambda item: str(item["full_name"]))

    def resolve_ability(self, full_name: str) -> dict[str, Any]:
        for item in self.list_abilities():
            if item["full_name"] == full_name:
                return item
        raise CatalogError(f"ability 不存在: {full_name}")

    @staticmethod
    def _project_root(record: Any) -> Path:
        locator = str(getattr(record, "project_root_locator", "") or "")
        if not locator:
            return Path(".")
        try:
            return ProjectPaths.from_locator(locator).root
        except Exception:
            return Path(".")

    @staticmethod
    def _read_ability(manifest_path: Path) -> dict[str, Any] | None:
        try:
            manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        except OSError, yaml.YAMLError:
            return None
        if not isinstance(manifest, dict):
            return None
        identity = manifest.get("identity")
        if not isinstance(identity, dict):
            return None
        namespace = str(identity.get("namespace") or "")
        name = str(identity.get("name") or "")
        version = str(identity.get("version") or "")
        if not namespace or not name or not version:
            return None
        members = manifest.get("members")
        members = members if isinstance(members, list) else []
        skills = [
            item
            for item in members
            if isinstance(item, dict) and str(item.get("type") or "") == "skill"
        ]
        return {
            "full_name": f"{namespace}.{name}",
            "namespace": namespace,
            "name": name,
            "version": version,
            "title": str(manifest.get("title") or name),
            "description": str(manifest.get("description") or ""),
            "package_root": str(manifest_path.parent.resolve()),
            "member_count": len(members),
            "skill_count": len(skills),
        }
