# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 的跨 project 目录：轨迹链与 ability 包。

轨迹由 Subject 直接只读访问 action-chain SQLite；该读取能力不再放在 Core。
project 枚举走 ProjectStore，ability 目录来自 Subject 安装根。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlparse

import yaml

__all__ = ["CatalogError", "EvolutionCatalog", "SqliteProjectDirectory", "TrajectoryItem"]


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


def _read_text_blocks(message: Any) -> str:
    blocks = message.get("content_blocks") if isinstance(message, dict) else None
    if isinstance(blocks, list):
        texts = [
            str(block.get("text") or "")
            for block in blocks
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return " ".join(text for text in texts if text).strip()
    if isinstance(message, dict):
        return str(message.get("content") or "").strip()
    return ""


def _first_user(nodes: list[sqlite3.Row]) -> str:
    for node in nodes:
        raw = node["messages_delta"]
        try:
            messages = json.loads(raw) if raw else []
        except TypeError, json.JSONDecodeError:
            continue
        if not isinstance(messages, list):
            continue
        for message in messages:
            if isinstance(message, dict) and message.get("role") == "user":
                text = _read_text_blocks(message)
                if text:
                    return text[:160]
    return ""


def _ability_names(nodes: list[sqlite3.Row]) -> tuple[str, ...]:
    names: set[str] = set()
    for node in nodes:
        raw = node["ability_names"]
        try:
            values = json.loads(raw) if raw else []
        except TypeError, json.JSONDecodeError:
            continue
        if isinstance(values, list):
            names.update(str(value) for value in values if value)
    return tuple(sorted(names))


class SqliteProjectDirectory:
    """从 Subject 权威库只读枚举项目，提供目录所需的最小记录形状。"""

    def __init__(self, path: Path) -> None:
        """记录 Subject 数据库路径。"""
        self._path = path

    async def list(self, *, archived: bool = False) -> list[Any]:
        """列出未删除项目；归档项目仅在调用者明确要求时包含。"""
        if not self._path.is_file():
            return []
        source = self._path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(source, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                "SELECT project_id, name, project_root_locator, archived_at, deleted_at, "
                "status FROM subject_projects WHERE deleted_at IS NULL "
                "ORDER BY project_id"
            ).fetchall()
        finally:
            connection.close()
        return [
            SimpleNamespace(
                project_id=str(row["project_id"]),
                name=str(row["name"]),
                project_root_locator=str(row["project_root_locator"] or ""),
            )
            for row in rows
            if row["status"] != "deleted"
            and row["archived_at"] is None
            and (archived or row["status"] != "archived")
        ]


class EvolutionCatalog:
    """只读目录查询；轨迹由 Subject 直接读取 action-chain SQLite。"""

    def __init__(
        self,
        *,
        project_store: Any | None = None,
        project_store_provider: Callable[[], Any | None] | None = None,
        ability_roots: tuple[Path, ...] = (),
    ) -> None:
        self._project_store = project_store
        self._project_store_provider = project_store_provider
        self._ability_roots = ability_roots

    def _project_store_value(self) -> Any | None:
        project_store = self._project_store
        if project_store is None and self._project_store_provider is not None:
            project_store = self._project_store_provider()
        return project_store

    async def list_trajectories(self) -> list[TrajectoryItem]:
        project_store = self._project_store_value()
        if project_store is None:
            raise CatalogError("轨迹目录需要 ProjectStore")
        records = await project_store.list(archived=False)
        items: list[TrajectoryItem] = []
        for record in records:
            project_root = self._project_root(record)
            source = project_root / "db" / "action-chains.sqlite3"
            if not source.is_file():
                continue
            try:
                items.extend(
                    self._read_project(
                        source,
                        project_id=str(record.project_id),
                        project_name=str(record.name),
                    )
                )
            except sqlite3.Error:
                continue
        items.sort(key=lambda item: item.updated_at, reverse=True)
        return items

    async def resolve_trajectories(
        self,
        session_ids: tuple[str, ...] = (),
        *,
        selections: tuple[tuple[str, str], ...] = (),
    ) -> list[TrajectoryItem]:
        """解析轨迹选择，支持同一任务聚合多个 project。

        ``selections`` 为 ``(project_id, session_id)``，可避免不同 project
        的 session_id 冲突；旧调用可继续只传 ``session_ids``。
        """
        if not session_ids and not selections:
            raise CatalogError("至少选择一条轨迹链")
        all_items = await self.list_trajectories()
        if selections:
            by_key = {(item.project_id, item.session_id): item for item in all_items}
            missing = [
                f"{project_id}/{session_id}"
                for project_id, session_id in selections
                if (project_id, session_id) not in by_key
            ]
            if missing:
                raise CatalogError(f"轨迹不存在: {', '.join(missing)}")
            return [by_key[selection] for selection in selections]
        by_session: dict[str, TrajectoryItem] = {}
        duplicates: set[str] = set()
        for item in all_items:
            if item.session_id in by_session:
                duplicates.add(item.session_id)
            by_session[item.session_id] = item
        if duplicates:
            raise CatalogError(
                "存在跨 project 重复的 session_id，请按 project 选择轨迹: "
                + ", ".join(sorted(duplicates))
            )
        missing = [session_id for session_id in session_ids if session_id not in by_session]
        if missing:
            raise CatalogError(f"轨迹不存在: {', '.join(missing)}")
        return [by_session[session_id] for session_id in session_ids]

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

    def _read_project(
        self, source: Path, *, project_id: str, project_name: str
    ) -> list[TrajectoryItem]:
        connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            sessions = connection.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC"
            ).fetchall()
            items: list[TrajectoryItem] = []
            for session in sessions:
                session_id = str(session["session_id"])
                branch_id = str(session["active_branch_id"] or "")
                if not branch_id:
                    branch = connection.execute(
                        "SELECT branch_id FROM branches WHERE session_id = ? "
                        "ORDER BY created_at DESC LIMIT 1",
                        (session_id,),
                    ).fetchone()
                    branch_id = str(branch["branch_id"]) if branch else ""
                if not branch_id:
                    continue
                nodes = connection.execute(
                    "SELECT * FROM nodes WHERE session_id = ? AND created_on_branch_id = ? "
                    "ORDER BY timestamp, id",
                    (session_id, branch_id),
                ).fetchall()
                if not nodes:
                    continue
                items.append(
                    TrajectoryItem(
                        session_id=session_id,
                        project_id=project_id,
                        project_name=project_name,
                        branch_id=branch_id,
                        title=_first_user(nodes) or str(session["name"] or "未命名轨迹"),
                        node_count=len(nodes),
                        started_at=str(session["created_at"] or ""),
                        updated_at=str(
                            nodes[-1]["timestamp"]
                            or session["updated_at"]
                            or session["created_at"]
                            or ""
                        ),
                        ability_names=_ability_names(nodes),
                        source_db=source,
                    )
                )
            return items
        finally:
            connection.close()

    @staticmethod
    def _project_root(record: Any) -> Path:
        locator = str(getattr(record, "project_root_locator", "") or "")
        if not locator:
            return Path(".")
        if locator.startswith("file:"):
            raw = unquote(urlparse(locator).path)
            if len(raw) >= 3 and raw[0] == "/" and raw[2] == ":":
                raw = raw[1:]
            return Path(raw)
        return Path(locator)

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
