# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agent 实例配置快照：Core 的运行期配置权威。

位置的唯一来源是 ``<project_root>/db/agents.sqlite3``（由装配层按项目根派生）。
本模块只负责持久化事实，不解释权限、不复制授权行——授权仍在项目的
``action-chains.sqlite3`` 关系库里。

为什么需要它：模板是「创建时的填充输入」，Agent 启动后配置以 Core 为准。
没有这份快照，重启就只能回读模板，等于把配置权威又交回 Subject。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

__all__ = [
    "AgentConfigConflictError",
    "AgentInstanceRecord",
    "AgentInstanceStore",
    "AgentInstanceStoreError",
    "SCHEMA_COMPONENT",
    "SCHEMA_VERSION",
]

logger = logging.getLogger(__name__)

SCHEMA_COMPONENT = "agent_instance_store"
"""本库独立的 schema 组件名；与 subject 的 ``project_store`` 版本互不影响。"""

SCHEMA_VERSION = 2
"""当前 schema 版本；读到更高版本一律 fail-fast，不做降级猜测。"""

_DDL = """
CREATE TABLE IF NOT EXISTS agent_schema_versions (
    component TEXT PRIMARY KEY,
    version   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_instances (
    agent_id       TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    config         TEXT NOT NULL,
    members        TEXT NOT NULL DEFAULT '[]',
    surface        TEXT,
    mcp_refs       TEXT NOT NULL DEFAULT '[]',
    incarnation_id TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    config_revision INTEGER NOT NULL DEFAULT 0 CHECK(config_revision >= 0)
);
"""


class AgentInstanceStoreError(RuntimeError):
    """实例快照存储错误：版本不兼容或库未打开。"""


class AgentConfigConflictError(AgentInstanceStoreError):
    """配置修订冲突，携带事务中读取的当前修订。"""

    def __init__(self, revision: int) -> None:
        super().__init__("agent_config_conflict")
        self.revision = revision


@dataclass(frozen=True)
class AgentInstanceRecord:
    """一个实例的持久配置。

    ``members`` 是创建时冻结的 L2 申请（逐成员权限），不是授权行；
    授权事实在关系库里，两者不互相复制。
    """

    agent_id: str
    name: str
    config: dict[str, Any]
    members: list[dict[str, Any]] = field(default_factory=list)
    surface: dict[str, Any] | None = None
    mcp_refs: list[str] = field(default_factory=list)
    incarnation_id: str | None = None
    created_at: str = ""
    updated_at: str = ""
    config_revision: int = 0

    def to_wire(self) -> dict[str, Any]:
        """快照的可序列化形态（读面之外不参与 wire 契约）。"""
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "config": dict(self.config),
            "members": [dict(item) for item in self.members],
            "surface": dict(self.surface) if self.surface is not None else None,
            "mcp_refs": list(self.mcp_refs),
            "incarnation_id": self.incarnation_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "config_revision": self.config_revision,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def _upgrade_v1_to_v2(db: aiosqlite.Connection) -> None:
    """给既有配置添加独立修订，在同一事务内记录升级。"""
    await db.execute(
        "ALTER TABLE agent_instances ADD COLUMN config_revision "
        "INTEGER NOT NULL DEFAULT 0 CHECK(config_revision >= 0)"
    )
    await db.execute(
        "UPDATE agent_schema_versions SET version=? WHERE component=?",
        (SCHEMA_VERSION, SCHEMA_COMPONENT),
    )


class AgentInstanceStore:
    """项目实例快照库，配置、绑定和运行回执由各自的字段级方法写入。"""

    def __init__(self, db_path: str | Path, *, read_only: bool = False) -> None:
        self._path = Path(db_path)
        self._read_only = read_only
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def path(self) -> Path:
        """实例快照库的路径。"""
        return self._path

    async def start(self) -> None:
        """打开数据库，写连接在事务内建表或迁移。"""
        async with self._lock:
            if self._db is not None:
                return
            if self._read_only:
                target = self._path.resolve().as_uri() + "?mode=ro"
            else:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                target = str(self._path)
            db = await aiosqlite.connect(target, uri=self._read_only, isolation_level=None)
            db.row_factory = aiosqlite.Row
            try:
                await db.execute("PRAGMA busy_timeout=5000")
                if self._read_only:
                    await self._check_version(db, initialize=False)
                else:
                    await db.execute("BEGIN IMMEDIATE")
                    for statement in _DDL.split(";"):
                        if statement.strip():
                            await db.execute(statement)
                    await self._check_version(db, initialize=True)
                    await db.commit()
            except BaseException:
                await db.close()
                raise
            self._db = db
            logger.debug("AgentInstanceStore started (db=%s)", self._path)

    async def close(self) -> None:
        """关闭连接，重复关闭安全。"""
        async with self._lock:
            db = self._db
            self._db = None
            if db is not None:
                await db.close()

    def _require_db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise AgentInstanceStoreError(f"agent instance store not started: {self._path}")
        return self._db

    async def _check_version(self, db: aiosqlite.Connection, *, initialize: bool) -> None:
        rows = await db.execute_fetchall(
            "SELECT version FROM agent_schema_versions WHERE component=?",
            (SCHEMA_COMPONENT,),
        )
        if not rows and initialize:
            await db.execute(
                "INSERT INTO agent_schema_versions(component, version) VALUES(?, ?)",
                (SCHEMA_COMPONENT, SCHEMA_VERSION),
            )
            return
        current = rows[0]["version"] if rows else None
        if current not in (1, SCHEMA_VERSION):
            raise AgentInstanceStoreError(
                f"{SCHEMA_COMPONENT} unsupported schema version {current}: {self._path}"
            )
        if current == 1 and initialize:
            await _upgrade_v1_to_v2(db)

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._lock:
            db = self._require_db()
            if self._read_only:
                raise AgentInstanceStoreError("agent instance store is read-only")
            await db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def save(
        self,
        *,
        agent_id: str,
        name: str,
        config: dict[str, Any],
        members: list[dict[str, Any]] | None = None,
        surface: dict[str, Any] | None = None,
        mcp_refs: list[str] | None = None,
        incarnation_id: str | None = None,
    ) -> AgentInstanceRecord:
        """新建或整体替换装配快照，保留首次创建时间。"""
        now = _now()
        async with self._write() as db:
            rows = await db.execute_fetchall(
                "INSERT INTO agent_instances("
                "agent_id, name, config, members, surface, mcp_refs, incarnation_id,"
                " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(agent_id) DO UPDATE SET"
                " config_revision=config_revision+(name IS NOT excluded.name"
                " OR config IS NOT excluded.config OR members IS NOT excluded.members"
                " OR surface IS NOT excluded.surface OR mcp_refs IS NOT excluded.mcp_refs),"
                " name=excluded.name, config=excluded.config, members=excluded.members,"
                " surface=excluded.surface, mcp_refs=excluded.mcp_refs,"
                " incarnation_id=excluded.incarnation_id, updated_at=excluded.updated_at"
                " RETURNING *",
                (
                    agent_id,
                    name,
                    json.dumps(config, ensure_ascii=False, sort_keys=True),
                    json.dumps(list(members or []), ensure_ascii=False, sort_keys=True),
                    json.dumps(surface, ensure_ascii=False, sort_keys=True)
                    if surface is not None
                    else None,
                    json.dumps(list(mcp_refs or []), ensure_ascii=False, sort_keys=True),
                    incarnation_id,
                    now,
                    now,
                ),
            )
            return self._record(rows[0])

    async def update_model(
        self, agent_id: str, changes: dict[str, Any], *, expected_revision: int | None = None
    ) -> AgentInstanceRecord | None:
        """合并已校验的模型字段，按需对配置修订执行条件更新。"""
        if not changes or changes.keys() - {"endpoint_name", "model_overrides"}:
            raise ValueError("invalid model configuration fields")
        async with self._write() as db:
            record = await self._get(db, agent_id)
            if record is None:
                return None
            if expected_revision is not None and record.config_revision != expected_revision:
                raise AgentConfigConflictError(record.config_revision)
            config = {**record.config, **changes}
            rows = await db.execute_fetchall(
                "UPDATE agent_instances SET config=?, config_revision=config_revision+1,"
                " updated_at=? WHERE agent_id=? RETURNING *",
                (json.dumps(config, ensure_ascii=False, sort_keys=True), _now(), agent_id),
            )
            return self._record(rows[0])

    async def set_incarnation(self, agent_id: str, incarnation_id: str | None) -> None:
        """只记录已装配的运行代次，保留并发保存的配置及成员绑定。"""
        async with self._write() as db:
            await db.execute(
                "UPDATE agent_instances SET incarnation_id=?, updated_at=? WHERE agent_id=?",
                (incarnation_id, _now(), agent_id),
            )

    async def set_member_bindings(
        self, agent_id: str, bound: Collection[str]
    ) -> AgentInstanceRecord | None:
        """更新已存在成员的绑定轴，同时兼容旧快照的 available 键。"""
        wanted = set(bound)
        async with self._write() as db:
            record = await self._get(db, agent_id)
            if record is None:
                return None
            for item in record.members:
                axes = dict(item.get("axes") or {})
                bound_now = str(item.get("member") or "") in wanted
                axes["bind"] = bound_now
                if "available" in axes:
                    axes["available"] = bound_now
                item["axes"] = axes
            rows = await db.execute_fetchall(
                "UPDATE agent_instances SET members=?, updated_at=? WHERE agent_id=? RETURNING *",
                (json.dumps(record.members, ensure_ascii=False, sort_keys=True), _now(), agent_id),
            )
            return self._record(rows[0])

    async def get(self, agent_id: str) -> AgentInstanceRecord | None:
        """按 Agent ID 读取快照，缺失时返回 None。"""
        async with self._lock:
            return await self._get(self._require_db(), agent_id)

    async def _get(self, db: aiosqlite.Connection, agent_id: str) -> AgentInstanceRecord | None:
        rows = await db.execute_fetchall(
            "SELECT * FROM agent_instances WHERE agent_id=?", (agent_id,)
        )
        return self._record(rows[0]) if rows else None

    @staticmethod
    def _record(row: aiosqlite.Row) -> AgentInstanceRecord:
        surface = json.loads(row["surface"]) if row["surface"] else None
        return AgentInstanceRecord(
            agent_id=str(row["agent_id"]),
            name=str(row["name"]),
            config=json.loads(row["config"]),
            members=json.loads(row["members"]),
            surface=surface,
            mcp_refs=json.loads(row["mcp_refs"]),
            incarnation_id=row["incarnation_id"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            config_revision=row["config_revision"] if "config_revision" in row.keys() else 0,
        )

    async def delete(self, agent_id: str) -> bool:
        """删除快照，返回本次是否删除了一行。"""
        async with self._write() as db:
            cursor = await db.execute("DELETE FROM agent_instances WHERE agent_id=?", (agent_id,))
            return cursor.rowcount > 0
