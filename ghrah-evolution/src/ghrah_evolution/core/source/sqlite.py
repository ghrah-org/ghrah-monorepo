# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""只读 sqlite 会话源。

只读边界：连接使用 ``mode=ro`` 并打开 ``query_only``；本模块不执行任何写语句。
可选表（``mm_deliveries``、``ability_*``）缺失时降级为空映射，不猜测成员归属。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ghrah_evolution.core.domain.errors import (
    BranchNotFoundError,
    SessionNotFoundError,
    SourceError,
    SourceSchemaError,
)
from ghrah_evolution.core.domain.models import (
    BranchRef,
    SessionRef,
    SourceInfo,
    ToolBinding,
)

__all__ = ["CONTEXT_SCHEMA_VERSION", "ABILITY_TREE_SCHEMA_VERSION", "SqliteSessionSource"]

CONTEXT_SCHEMA_VERSION = 4
ABILITY_TREE_SCHEMA_VERSION = 6
_REQUIRED_TABLES = frozenset({"nodes", "sessions", "branches"})


def _row_text(row: sqlite3.Row, key: str) -> str | None:
    value = row[key]
    return None if value is None else str(value)


def _json_object(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


class SqliteSessionSource:
    """一个只读会话库；应使用 ``with`` 管理连接生命周期。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).expanduser().resolve()
        if not self._path.is_file():
            raise SourceError(f"会话库不存在: {self._path}")
        try:
            self._connection = sqlite3.connect(
                f"file:{self._path.as_posix()}?mode=ro",
                uri=True,
            )
        except sqlite3.Error as exc:  # pragma: no cover - 平台相关
            raise SourceError(f"无法打开会话库: {self._path}") from exc
        try:
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA query_only = ON")
            self._validate_schema()
        except Exception:
            # 构造失败时 with 不会进入 __exit__，必须在这里释放已打开的连接。
            self._connection.close()
            raise

    @classmethod
    def open(cls, path: str | Path) -> SqliteSessionSource:
        """打开会话库；等价于构造后由调用方负责 ``close``。"""
        return cls(path)

    def __enter__(self) -> SqliteSessionSource:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """关闭连接；重复调用安全。"""
        self._connection.close()

    def _table_exists(self, name: str) -> bool:
        row = self._connection.execute(
            "select 1 from sqlite_master where type = 'table' and name = ?",
            (name,),
        ).fetchone()
        return row is not None

    def _validate_schema(self) -> None:
        missing = sorted(table for table in _REQUIRED_TABLES if not self._table_exists(table))
        if missing:
            raise SourceSchemaError(f"会话库缺少必要表: {', '.join(missing)}")
        for table in ("context_schema", "ability_tree_schema"):
            if not self._table_exists(table):
                continue
            expected = (
                CONTEXT_SCHEMA_VERSION if table == "context_schema" else ABILITY_TREE_SCHEMA_VERSION
            )
            actual = self._schema_version(table)
            if actual is not None and actual != expected:
                raise SourceSchemaError(f"{table}.version={actual}，期望 {expected}")
        columns = {
            row["name"] for row in self._connection.execute("pragma table_info(nodes)").fetchall()
        }
        required = {"id", "session_id", "iteration", "messages_delta", "messages_snapshot"}
        missing_columns = sorted(required - columns)
        if missing_columns:
            raise SourceSchemaError(f"nodes 缺少列: {', '.join(missing_columns)}")

    def _schema_version(self, table: str) -> int | None:
        try:
            row = self._connection.execute(f"select version from {table} limit 1").fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        value = row["version"]
        return int(value) if value is not None else None

    def info(self) -> SourceInfo:
        """返回 schema 版本与行数摘要。"""
        session_count = self._connection.execute("select count(*) from sessions").fetchone()[0]
        node_count = self._connection.execute("select count(*) from nodes").fetchone()[0]
        return SourceInfo(
            path=self._path,
            context_schema_version=self._schema_version("context_schema"),
            ability_tree_schema_version=self._schema_version("ability_tree_schema"),
            session_count=int(session_count),
            node_count=int(node_count),
        )

    def _branches(self) -> dict[str, tuple[BranchRef, ...]]:
        if not self._table_exists("branches"):
            return {}
        rows = self._connection.execute(
            "select * from branches order by created_at, branch_id"
        ).fetchall()
        grouped: dict[str, list[BranchRef]] = {}
        for row in rows:
            branch = BranchRef(
                branch_id=str(row["branch_id"]),
                name=str(row["name"] or ""),
                head_node_id=_row_text(row, "head_node_id"),
                lifecycle=str(row["lifecycle"] or ""),
                parent_branch_id=_row_text(row, "parent_branch_id"),
            )
            grouped.setdefault(str(row["session_id"]), []).append(branch)
        return {key: tuple(value) for key, value in grouped.items()}

    def list_sessions(
        self,
        *,
        agent_ids: tuple[str, ...] | None = None,
        session_ids: tuple[str, ...] | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> list[SessionRef]:
        """列出会话；过滤在 Python 侧完成，避免拼接 SQL 片段。"""
        branches = self._branches()
        rows = self._connection.execute("select * from sessions").fetchall()
        agent_filter = set(agent_ids) if agent_ids else None
        session_filter = set(session_ids) if session_ids else None
        result: list[SessionRef] = []
        for row in rows:
            session_id = str(row["session_id"])
            agent_name = str(row["agent_name"])
            created_at = _row_text(row, "created_at")
            if agent_filter is not None and agent_name not in agent_filter:
                continue
            if session_filter is not None and session_id not in session_filter:
                continue
            if since is not None and created_at is not None and created_at < since:
                continue
            if until is not None and created_at is not None and created_at > until:
                continue
            result.append(self._session_from_row(row, branches.get(session_id, ())))
        result.sort(key=lambda item: (item.created_at or "", item.session_id))
        return result

    def get_session(self, session_id: str) -> SessionRef:
        """按 id 取会话；不存在时抛 ``SessionNotFound``。"""
        row = self._connection.execute(
            "select * from sessions where session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise SessionNotFoundError(f"会话不存在: {session_id}")
        return self._session_from_row(row, self._branches().get(str(row["session_id"]), ()))

    @staticmethod
    def _session_from_row(row: sqlite3.Row, branches: tuple[BranchRef, ...]) -> SessionRef:
        return SessionRef(
            session_id=str(row["session_id"]),
            agent_name=str(row["agent_name"]),
            name=_row_text(row, "name"),
            root_node_id=_row_text(row, "root_node_id"),
            active_branch_id=_row_text(row, "active_branch_id"),
            lifecycle=str(row["lifecycle"] or ""),
            system_prompt=_row_text(row, "system_prompt"),
            created_at=_row_text(row, "created_at"),
            branches=branches,
        )

    @staticmethod
    def choose_branch(session: SessionRef, branch_id: str | None = None) -> BranchRef:
        """选择分支：显式 id > active_branch_id > 第一个；没有分支时用空分支。"""
        if branch_id is not None:
            for branch in session.branches:
                if branch.branch_id == branch_id:
                    return branch
            raise BranchNotFoundError(f"会话 {session.session_id} 不存在分支 {branch_id}")
        if session.active_branch_id is not None:
            for branch in session.branches:
                if branch.branch_id == session.active_branch_id:
                    return branch
        if session.branches:
            return session.branches[0]
        return BranchRef(
            branch_id="",
            name="",
            head_node_id=session.root_node_id,
            lifecycle=session.lifecycle,
            parent_branch_id=None,
        )

    def nodes(self, session_id: str, branch_id: str) -> tuple[sqlite3.Row, ...]:
        """按 iteration/timestamp 升序取一条分支的节点。"""
        if branch_id:
            rows = self._connection.execute(
                "select * from nodes where session_id = ? and created_on_branch_id = ? "
                "order by iteration, timestamp",
                (session_id, branch_id),
            ).fetchall()
        else:
            rows = self._connection.execute(
                "select * from nodes where session_id = ? order by iteration, timestamp",
                (session_id,),
            ).fetchall()
        return tuple(rows)

    def deliveries(self, session_id: str) -> tuple[dict[str, Any], ...]:
        """读取投递表；表缺失时返回空元组。"""
        if not self._table_exists("mm_deliveries"):
            return ()
        rows = self._connection.execute(
            "select * from mm_deliveries where target_session_id = ? "
            "or target_session_id is null order by seq",
            (session_id,),
        ).fetchall()
        return tuple(dict(row) for row in rows)

    def ability_catalog(self) -> dict[str, dict[str, Any]]:
        """别名 → ability 包身份；用于把 ``load_skill`` 结果归到 skill 成员。

        与 ``tool_bindings`` 不同，这里覆盖只有 skill、没有可绑定工具的包。
        表缺失或身份不完整时返回已有部分，不抛错。
        """
        required = ("ability_grants", "ability_instances", "ability_versions")
        if not all(self._table_exists(table) for table in required):
            return {}
        try:
            grants = self._connection.execute(
                "select alias, instance from ability_grants"
            ).fetchall()
            instances = self._connection.execute(
                "select id, digest from ability_instances"
            ).fetchall()
            versions = self._connection.execute(
                "select digest, definition from ability_versions"
            ).fetchall()
        except sqlite3.Error:
            return {}
        alias_to_instance = {str(row["alias"]): str(row["instance"]) for row in grants}
        instance_to_digest = {str(row["id"]): str(row["digest"]) for row in instances}
        digest_to_definition = {
            str(row["digest"]): _json_object(row["definition"]) for row in versions
        }
        result: dict[str, dict[str, Any]] = {}
        for alias, instance in alias_to_instance.items():
            digest = instance_to_digest.get(instance)
            definition = digest_to_definition.get(digest) if digest is not None else {}
            identity = definition.get("identity") if isinstance(definition, dict) else None
            if not isinstance(identity, dict):
                continue
            namespace = identity.get("namespace")
            package_name = identity.get("name")
            version = identity.get("version")
            if not isinstance(namespace, str) or not isinstance(package_name, str):
                continue
            result[alias] = {
                "full_name": f"{namespace}.{package_name}",
                "version": version if isinstance(version, str) else None,
                "version_digest": digest,
            }
        return result

    def tool_bindings(self) -> dict[str, ToolBinding]:
        """工具名 → 成员与包身份；表缺失或映射不完整时返回已有部分。"""
        required = ("ability_tools", "ability_grants", "ability_instances", "ability_versions")
        if not all(self._table_exists(table) for table in required):
            return {}
        try:
            tools = self._connection.execute(
                "select name, alias, member from ability_tools"
            ).fetchall()
            grants = self._connection.execute(
                "select alias, instance from ability_grants"
            ).fetchall()
            instances = self._connection.execute(
                "select id, digest from ability_instances"
            ).fetchall()
            versions = self._connection.execute(
                "select digest, definition from ability_versions"
            ).fetchall()
        except sqlite3.Error:
            return {}
        alias_to_instance = {str(row["alias"]): str(row["instance"]) for row in grants}
        instance_to_digest = {str(row["id"]): str(row["digest"]) for row in instances}
        digest_to_definition = {
            str(row["digest"]): _json_object(row["definition"]) for row in versions
        }
        result: dict[str, ToolBinding] = {}
        for row in tools:
            name = str(row["name"])
            alias = str(row["alias"])
            member = str(row["member"])
            instance = alias_to_instance.get(alias)
            digest = instance_to_digest.get(instance) if instance is not None else None
            definition = digest_to_definition.get(digest) if digest is not None else {}
            identity = definition.get("identity") if isinstance(definition, dict) else None
            full_name: str | None = None
            version: str | None = None
            namespace: str | None = None
            if isinstance(identity, dict):
                namespace_value = identity.get("namespace")
                package_name = identity.get("name")
                if isinstance(namespace_value, str) and isinstance(package_name, str):
                    namespace = namespace_value
                    full_name = f"{namespace_value}.{package_name}"
                if isinstance(identity.get("version"), str):
                    version = identity["version"]
            member_type = "mcp" if namespace == "mcp" else _member_type(definition, member)
            result[name] = ToolBinding(
                tool_name=name,
                alias=alias,
                member=member,
                member_type=member_type,
                full_name=full_name,
                version=version,
                version_digest=digest,
            )
        return result


def _member_type(definition: dict[str, Any], member: str) -> str:
    """从定义推断成员类型；无法判断时返回 ``unknown``。"""
    for key, value in (("operations", "operation"), ("skills", "skill"), ("mcp", "mcp")):
        container = definition.get(key)
        if isinstance(container, dict) and member in container:
            return value
    return "unknown"
