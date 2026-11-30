# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""SqliteBackend：基于 SQLite 的持久化后端。

使用 aiosqlite 实现异步 SQLite 操作，WAL 模式支持并发读。
所有写入操作在事务中执行，保证原子性。

设计要点：
    - WAL 模式：支持并发读写，适合 Subject 单写多读场景
    - 事务保证：批量操作使用显式事务
    - 序列化兼容：复用 serialization.py 中的函数
    - 连接管理：支持 async with 上下文管理器
    - run_id：进程级运行标识
    - sessions/branches/nodes：独立 Root、Head 引用与不可变节点
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from ghrah.context.chain import ActionChain
from ghrah.context.node import ContextNode
from ghrah.context.persistence.backend import PersistenceBackend
from ghrah.context.persistence.catalog import ContextChainMeta
from ghrah.context.persistence.changes import ContextChanges
from ghrah.context.persistence.checkpoint import ContextCheckpoint, SnapshotPayloads
from ghrah.context.persistence.serialization import (
    deserialize_action_session,
    deserialize_branch,
    deserialize_node,
    serialize_action_session,
    serialize_branch,
    serialize_node,
)
from ghrah.context.persistence.sqlite_turn_store import SqliteTurnStore
from ghrah.context.turn import backfill_start
from ghrah.context.turn_store import TurnStore

logger = logging.getLogger(__name__)

__all__ = ["SqliteBackend"]


class _BackendTurnStore(SqliteTurnStore):
    """把轮次事务桥接到宿主 :class:`SqliteBackend` 的写锁与连接。"""

    def __init__(self, backend: SqliteBackend) -> None:
        self._backend = backend

    @property
    def db_path(self) -> Path:
        return self._backend.db_path

    def transaction(self) -> AbstractAsyncContextManager[aiosqlite.Connection]:
        return self._backend.transaction()

    async def _apply_chain_changes(self, db: aiosqlite.Connection, changes: ContextChanges) -> None:
        await self._backend.apply_changes_in_transaction(db, changes)


# 节点表查询的列名列表，保持 SELECT 和 _row_to_dict 一致
_NODE_COLUMNS = (
    "id, parent_id, agent_name, session_id, created_on_branch_id, timestamp, iteration, "
    "is_snapshot, ability_names, agent_state, "
    "messages_delta, messages_snapshot, action_results, metadata, turn_id"
)

# 按载荷投影策略替换 messages_snapshot 列：root 与 compact 是语义边界，
# 只有它们能作为独立回放起点；其余节点即使历史上带过周期快照载荷也不加载。
_SNAPSHOT_BOUNDARY_EXPR = (
    "CASE WHEN parent_id IS NULL "
    "OR json_extract(metadata, '$.node_kind') = 'compact' "
    "THEN messages_snapshot ELSE NULL END AS messages_snapshot"
)
_SNAPSHOT_NULL_EXPR = "NULL AS messages_snapshot"


def _projected_node_columns(policy: SnapshotPayloads, schema_version: int) -> str:
    """按快照载荷投影策略生成 nodes 查询列清单。"""
    columns = _NODE_COLUMNS if schema_version == 4 else _NODE_COLUMNS.removesuffix(", turn_id")
    if policy == "all":
        return columns
    replacement = _SNAPSHOT_BOUNDARY_EXPR if policy == "boundaries" else _SNAPSHOT_NULL_EXPR
    return columns.replace("messages_snapshot", replacement)


# 数据库建表 DDL
_SCHEMA_SQL = """
CREATE TABLE context_schema (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    version   INTEGER NOT NULL
);
INSERT INTO context_schema (singleton, version) VALUES (1, 4);

CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    metadata      TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS agents (
    agent_name   TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES runs(run_id),
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id        TEXT PRIMARY KEY,
    agent_name        TEXT NOT NULL,
    name              TEXT NOT NULL DEFAULT 'Session 1',
    root_node_id      TEXT NOT NULL,
    active_branch_id TEXT NOT NULL,
    lifecycle         TEXT NOT NULL DEFAULT 'open',
    origin_agent_name TEXT,
    origin_session_id TEXT,
    origin_node_id   TEXT,
    system_prompt     TEXT DEFAULT '',
    created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    metadata          TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS branches (
    branch_id         TEXT PRIMARY KEY,
    session_id        TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    name              TEXT NOT NULL,
    head_node_id      TEXT NOT NULL,
    lifecycle         TEXT NOT NULL DEFAULT 'open',
    parent_branch_id  TEXT,
    fork_point_node_id TEXT,
    created_at        TEXT NOT NULL,
    metadata          TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS nodes (
    id                TEXT PRIMARY KEY,
    parent_id         TEXT,
    agent_name        TEXT NOT NULL REFERENCES agents(agent_name),
    session_id        TEXT NOT NULL DEFAULT '',
    timestamp         TEXT NOT NULL,
    iteration         INTEGER NOT NULL DEFAULT 0,
    created_on_branch_id TEXT NOT NULL,
    is_snapshot       INTEGER NOT NULL DEFAULT 0,
    ability_names     TEXT NOT NULL DEFAULT '[]',
    agent_state       TEXT NOT NULL DEFAULT '{}',
    messages_delta    TEXT NOT NULL DEFAULT '[]',
    messages_snapshot TEXT,
    action_results    TEXT NOT NULL DEFAULT '[]',
    metadata          TEXT NOT NULL DEFAULT '{}',
    created_at        TEXT NOT NULL DEFAULT CURRENT_timestamp,
    turn_id           TEXT
);

CREATE TABLE IF NOT EXISTS chain_meta (
    agent_name        TEXT PRIMARY KEY REFERENCES agents(agent_name),
    active_session_id TEXT NOT NULL DEFAULT '',
    updated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_nodes_agent ON nodes(agent_name);
CREATE INDEX IF NOT EXISTS idx_nodes_parent ON nodes(parent_id);
CREATE INDEX IF NOT EXISTS idx_nodes_branch ON nodes(session_id, created_on_branch_id);
CREATE INDEX IF NOT EXISTS idx_nodes_iteration ON nodes(agent_name, iteration);
CREATE INDEX IF NOT EXISTS idx_nodes_session ON nodes(session_id);
CREATE INDEX IF NOT EXISTS idx_agents_run ON agents(run_id);
CREATE INDEX IF NOT EXISTS idx_sessions_agent ON sessions(agent_name);
CREATE INDEX IF NOT EXISTS idx_branches_session ON branches(session_id);
"""


_TURN_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS turns (
    turn_id TEXT PRIMARY KEY,
    agent_name TEXT NOT NULL,
    session_id TEXT NOT NULL,
    branch_id TEXT,
    end_branch_id TEXT,
    base_node_id TEXT,
    start_node_id TEXT,
    end_node_id TEXT,
    status TEXT NOT NULL CHECK (
        status IN ('open','waiting_hitl','closed','failed','interrupted','aborted','rolled_back')
    ),
    closing_kind TEXT,
    opener_delivery_id TEXT,
    opened_at TEXT NOT NULL,
    waiting_since TEXT,
    closed_at TEXT,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_turns_agent_status ON turns(agent_name, session_id, status);
CREATE INDEX IF NOT EXISTS idx_turns_opened ON turns(agent_name, opened_at);
CREATE INDEX IF NOT EXISTS idx_turns_session_opened ON turns(
    agent_name, session_id, opened_at, turn_id
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_turns_active ON turns(agent_name, session_id)
    WHERE status IN ('open','waiting_hitl');
CREATE INDEX IF NOT EXISTS idx_nodes_turn ON nodes(turn_id);
CREATE TABLE IF NOT EXISTS hitl_requests (
    request_id TEXT PRIMARY KEY,
    promise_id TEXT NOT NULL UNIQUE,
    agent_name TEXT NOT NULL,
    session_id TEXT NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(turn_id),
    delivery_id TEXT,
    last_node_id TEXT,
    ability_name TEXT NOT NULL,
    tool_call_id TEXT NOT NULL,
    tool_call TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL DEFAULT '',
    options TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (
        status IN ('pending','approved','rejected','expired','cancelled','orphaned')
    ),
    created_at TEXT NOT NULL,
    deadline_at TEXT,
    resolved_at TEXT,
    resolved_by TEXT,
    resolution TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_hitl_pending ON hitl_requests(agent_name, session_id, status);
CREATE INDEX IF NOT EXISTS idx_hitl_waiting_only ON hitl_requests(agent_name, session_id)
    WHERE status='pending';
CREATE INDEX IF NOT EXISTS idx_hitl_turn ON hitl_requests(turn_id);
"""


def _generate_run_id() -> str:
    """生成基于当前时间的 run ID。

    格式：run_{ISO8601 时间戳}
    示例：run_2026-04-21T16-30-00
    """
    now = datetime.now(UTC)
    ts = now.strftime("%Y-%m-%dT%H-%M-%S")
    return f"run_{ts}"


class SqliteBackend(PersistenceBackend):
    """基于 SQLite 的持久化后端，使用 aiosqlite 异步操作。

    适用于 Subject 层的本地持久化，使用 WAL 模式支持并发读。
    所有写入操作在事务中执行，保证原子性。

    数据按 run_id 隔离，每个 run 创建独立的 agents 记录。

    Args:
        db_path: SQLite 数据库文件路径，默认为 ~/.ghrah/data/ghrah.db
        run_id: 运行 ID，默认自动生成（格式：run_{ISO8601}）
        read_only: 只读查询既有数据库，不迁移建表或登记 run。
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        run_id: str | None = None,
        *,
        read_only: bool = False,
        immutable: bool = False,
    ) -> None:
        if db_path is None:
            db_path = Path.home() / ".ghrah" / "data" / "ghrah.db"
        if immutable and not read_only:
            raise ValueError("Immutable context databases require read-only access")
        self._db_path = Path(db_path)
        self._immutable = immutable
        self._domain_transaction: (
            Callable[[], AbstractAsyncContextManager[aiosqlite.Connection]] | None
        ) = None
        self._domain_connection: Callable[[], aiosqlite.Connection | None] | None = None
        self._run_id = run_id or _generate_run_id()
        self._db: aiosqlite.Connection | None = None
        self._initialized = False
        self._initialize_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._read_only = read_only
        self._context_schema_present = True
        self._schema_version = 0
        # 独立链库默认自带轮次存储：链表与 turns/hitl 表同文件，共用本后端的事务。
        # 受管消息运行时由同一存储域的消息存储覆盖为同域实例。
        self.turn_store: TurnStore | None = None if read_only else _BackendTurnStore(self)

    def bind_write_domain(
        self,
        transaction: Callable[[], AbstractAsyncContextManager[aiosqlite.Connection]],
        connection: Callable[[], aiosqlite.Connection | None],
        turn_store: TurnStore,
    ) -> None:
        """让受管链的写操作借用所属存储域事务。"""
        if self._read_only:
            raise ValueError("A read-only context backend cannot bind a writer")
        self._domain_transaction = transaction
        self._domain_connection = connection
        self.turn_store = turn_store

    @property
    def read_only(self) -> bool:
        """是否显式构造为无写能力的查询后端。"""
        return self._read_only

    @property
    def db_path(self) -> Path:
        """数据库文件路径。"""
        return self._db_path

    @property
    def connected(self) -> bool:
        """连接是否已建立。"""
        return self._db is not None

    @property
    def has_context_schema(self) -> bool:
        """已连接的库是否含链 schema。"""
        return self.connected and self._context_schema_present

    @property
    def run_id(self) -> str:
        """当前运行 ID。"""
        return self._run_id

    # ----------------------------------------------------------------
    # 连接管理
    # ----------------------------------------------------------------

    async def _ensure_db(self) -> aiosqlite.Connection:
        """确保数据库连接已建立并初始化。

        Returns:
            aiosqlite 连接对象

        Raises:
            RuntimeError: 数据库未通过 connect() 打开
        """
        if self._db is None:
            raise RuntimeError(
                "Database not connected. Use 'async with backend:' or call connect() first."
            )
        if not self._initialized:
            async with self._initialize_lock:
                if not self._initialized:
                    await self._initialize_schema()
                    self._initialized = True
        return self._db

    async def connect(self) -> None:
        """打开数据库连接并启用 WAL 模式。

        Raises:
            RuntimeError: 数据库连接已建立
        """
        if self._db is not None:
            raise RuntimeError("Database already connected.")

        if self._read_only or self._domain_transaction is not None:
            uri = self._db_path.resolve().as_uri() + "?mode=ro"
            if self._immutable:
                uri += "&immutable=1"
            self._db = await aiosqlite.connect(uri, uri=True, isolation_level=None)
            self._db.row_factory = aiosqlite.Row
            await self._initialize_read_connection(self._db)
            return

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        db = await aiosqlite.connect(str(self._db_path), isolation_level=None)
        self._db = db
        db.row_factory = aiosqlite.Row
        try:
            if await self._has_managed_marker(db):
                self.turn_store = None
                await self._initialize_read_connection(db)
                return
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=5000")
            await db.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            await self.close()
            raise
        logger.debug("SQLite database connected: %s", self._db_path)

    async def _initialize_read_connection(self, db: aiosqlite.Connection) -> None:
        """识别已有链 schema，并及时结束这次只读快照。"""
        try:
            await db.execute("PRAGMA query_only=ON")
            await db.execute("BEGIN")
            rows = await db.execute_fetchall(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('context_schema','sessions','chain_meta','nodes','branches')"
            )
            names = {row[0] for row in rows}
            self._context_schema_present = "context_schema" in names
            if self._context_schema_present:
                rows = await db.execute_fetchall(
                    "SELECT version FROM context_schema WHERE singleton=1"
                )
                if not rows or rows[0][0] not in (3, 4):
                    raise RuntimeError("Unsupported context database schema")
                self._schema_version = rows[0][0]
            elif names:
                raise RuntimeError("Unsupported context database schema")
            self._initialized = True
            await db.rollback()
        except BaseException:
            await self.close()
            raise

    async def initialize(self) -> None:
        """显式准备已连接数据库的 schema，无需读取虚构的 Agent checkpoint。"""
        await self._ensure_db()

    async def close(self) -> None:
        """关闭数据库连接。"""
        if self._db is not None:
            await self._db.close()
            self._db = None
            self._initialized = False
            self._schema_version = 0
            logger.debug("SQLite database closed: %s", self._db_path)

    @staticmethod
    async def _ensure_v4_schema(db: aiosqlite.Connection) -> None:
        columns = await (await db.execute("PRAGMA table_info(nodes)")).fetchall()
        if "turn_id" not in {row[1] for row in columns}:
            await db.execute("ALTER TABLE nodes ADD COLUMN turn_id TEXT")
        for statement in _TURN_SCHEMA_SQL.strip().rstrip(";").split(";"):
            await db.execute(statement)

    @staticmethod
    async def _has_managed_marker(db: aiosqlite.Connection) -> bool:
        rows = await db.execute_fetchall(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mm_meta'"
        )
        return bool(rows)

    @classmethod
    async def _require_standalone_write(cls, db: aiosqlite.Connection) -> None:
        if await cls._has_managed_marker(db):
            raise RuntimeError("Managed SQLite context writes require the storage domain")

    async def initialize_in_transaction(self, db: aiosqlite.Connection) -> None:
        """由事务宿主准备链表及 run，建表、升级与域初始化同步提交。"""
        if self._domain_connection is not None:
            if db is not self._domain_connection():
                raise ValueError("Transaction does not belong to the context storage domain")
        else:
            await self._require_standalone_write(db)
        tables = await db.execute_fetchall(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
        existing = {row[0] for row in tables}
        if "context_schema" in existing:
            rows = await db.execute_fetchall("SELECT version FROM context_schema WHERE singleton=1")
            if not rows or rows[0][0] not in (3, 4):
                raise RuntimeError("Unsupported context database schema; rebuild explicitly")
            version = rows[0][0]
        else:
            if existing - {name for name in existing if name.startswith(("mm_", "ability_"))}:
                raise RuntimeError(
                    "Legacy context database schema detected; delete it and rebuild explicitly"
                )
            for statement in _SCHEMA_SQL.strip().rstrip(";").split(";"):
                await db.execute(statement)
            version = 4
        await self._ensure_v4_schema(db)
        if version == 3:
            await db.execute("UPDATE context_schema SET version=4 WHERE singleton=1")
        await db.execute("INSERT OR IGNORE INTO runs (run_id) VALUES (?)", (self._run_id,))

    async def _initialize_schema(self) -> None:
        """在独立链事务内初始化 schema。"""
        assert self._db is not None
        db = self._db
        try:
            await db.execute("BEGIN IMMEDIATE")
            await self.initialize_in_transaction(db)
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
        self._schema_version = 4
        self._context_schema_present = True
        logger.debug("Database schema initialized for run: %s", self._run_id)

    @asynccontextmanager
    async def read_snapshot(self) -> AsyncIterator[aiosqlite.Connection]:
        """使用专用只读后端在同一快照执行多条查询。"""
        if not self._read_only:
            raise RuntimeError("A read snapshot requires a dedicated read-only backend")
        async with self._write_lock:
            db = await self._ensure_db()
            await db.execute("BEGIN")
            try:
                yield db
            finally:
                await db.rollback()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """持有后端写锁的独立写事务。"""
        if self._read_only:
            raise RuntimeError("A read-only backend cannot start a write transaction")
        if self._domain_transaction is not None:
            async with self._domain_transaction() as db:
                yield db
            return
        async with self._write_lock:
            db = await self._ensure_db()
            await self._require_standalone_write(db)
            try:
                await db.execute("BEGIN IMMEDIATE")
                await self._require_standalone_write(db)
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    # ----------------------------------------------------------------
    # 上下文管理器
    # ----------------------------------------------------------------

    async def __aenter__(self) -> SqliteBackend:
        """异步上下文管理器入口：打开连接。"""
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """异步上下文管理器出口：关闭连接。"""
        await self.close()

    # ----------------------------------------------------------------
    # 辅助方法
    # ----------------------------------------------------------------

    async def _ensure_agent(self, db: aiosqlite.Connection, agent_name: str) -> None:
        """确保 agent 记录存在。

        Args:
            db: 数据库连接
            agent_name: Agent 名称
        """
        await db.execute(
            "INSERT OR IGNORE INTO agents (agent_name, run_id) VALUES (?, ?)",
            (agent_name, self._run_id),
        )

    @staticmethod
    def _serialize_node_params(serialized: dict[str, Any]) -> tuple[Any, ...]:
        """将序列化后的节点 dict 转换为 SQL 参数元组。

        Args:
            serialized: serialize_node() 的输出 dict

        Returns:
            INSERT OR REPLACE 语句的参数元组
        """
        return (
            serialized["id"],
            serialized["parent_id"],
            serialized["agent_name"],
            serialized["session_id"],
            serialized["created_on_branch_id"],
            serialized["timestamp"],
            serialized["iteration"],
            1 if serialized["is_snapshot"] else 0,
            json.dumps(serialized["ability_names"], ensure_ascii=False),
            json.dumps(serialized["agent_state"], ensure_ascii=False),
            json.dumps(serialized["messages_delta"], ensure_ascii=False),
            json.dumps(serialized["messages_snapshot"], ensure_ascii=False)
            if serialized["messages_snapshot"] is not None
            else None,
            json.dumps(serialized["action_results"], ensure_ascii=False),
            json.dumps(serialized["metadata"], ensure_ascii=False),
            serialized.get("turn_id") or None,
        )

    # ----------------------------------------------------------------
    # PersistenceBackend 接口实现
    # ----------------------------------------------------------------

    async def apply_changes(self, changes: ContextChanges) -> None:
        """在单个 SQLite 事务中应用最小增量变更。"""
        async with self.transaction() as db:
            await self.apply_changes_in_transaction(db, changes)
            for node in sorted(changes.nodes, key=lambda node: node.iteration):
                if node.turn_id:
                    await backfill_start(db, node)

    async def apply_changes_in_transaction(
        self, db: aiosqlite.Connection, changes: ContextChanges
    ) -> None:
        """在同文件的既有事务中写上下文变更，由事务宿主负责提交或回滚。"""
        if not db.in_transaction:
            raise RuntimeError("An active transaction is required")
        databases = await (await db.execute("PRAGMA database_list")).fetchall()
        main = next(row for row in databases if row[1] == "main")
        if Path(main[2]).resolve() != self._db_path.resolve():
            raise ValueError("Transaction database does not match context backend")

        if self._domain_connection is not None:
            if db is not self._domain_connection():
                raise ValueError("Transaction does not belong to the context storage domain")
        else:
            await self._require_standalone_write(db)
        await self._ensure_agent(db, changes.agent_name)
        for branch_id in changes.delete_branch_ids:
            await db.execute("DELETE FROM branches WHERE branch_id = ?", (branch_id,))
        for session_id in changes.delete_session_ids:
            await db.execute("DELETE FROM nodes WHERE session_id = ?", (session_id,))
            await db.execute("DELETE FROM branches WHERE session_id = ?", (session_id,))
            await db.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
        for session in changes.sessions:
            data = serialize_action_session(session)
            await db.execute(
                """
                INSERT INTO sessions (
                    session_id, agent_name, name, root_node_id, active_branch_id,
                    lifecycle, origin_agent_name, origin_session_id, origin_node_id,
                    system_prompt, created_at, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    name=excluded.name,
                    root_node_id=excluded.root_node_id,
                    active_branch_id=excluded.active_branch_id,
                    lifecycle=excluded.lifecycle,
                    origin_agent_name=excluded.origin_agent_name,
                    system_prompt=excluded.system_prompt,
                    metadata=excluded.metadata
                """,
                (
                    data["session_id"],
                    data["agent_name"],
                    data["name"],
                    data["root_node_id"],
                    data["active_branch_id"],
                    data["lifecycle"],
                    data["origin_agent_name"],
                    data["origin_session_id"],
                    data["origin_node_id"],
                    data["system_prompt"],
                    data["created_at"],
                    json.dumps(data["metadata"], ensure_ascii=False),
                ),
            )
        for branch in changes.branches:
            data = serialize_branch(branch)
            await db.execute(
                """
                INSERT INTO branches (
                    branch_id, session_id, name, head_node_id, lifecycle,
                    parent_branch_id, fork_point_node_id, created_at, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(branch_id) DO UPDATE SET
                    name=excluded.name,
                    head_node_id=excluded.head_node_id,
                    lifecycle=excluded.lifecycle,
                    metadata=excluded.metadata
                """,
                (
                    data["branch_id"],
                    data["session_id"],
                    data["name"],
                    data["head_node_id"],
                    data["lifecycle"],
                    data["parent_branch_id"],
                    data["fork_point_node_id"],
                    data["created_at"],
                    json.dumps(data["metadata"], ensure_ascii=False),
                ),
            )
        for node in sorted(changes.nodes, key=lambda item: item.iteration):
            await db.execute(
                f"INSERT INTO nodes ({_NODE_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO NOTHING",
                self._serialize_node_params(serialize_node(node)),
            )
        if changes.active_session_id is not None:
            await db.execute(
                """
                INSERT INTO chain_meta (agent_name, active_session_id) VALUES (?, ?)
                ON CONFLICT(agent_name) DO UPDATE SET
                    active_session_id=excluded.active_session_id,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (changes.agent_name, changes.active_session_id),
            )

    async def _has_turn_schema(self, db: aiosqlite.Connection) -> bool:
        # 持有 v3 只读连接时，另一进程可能已完成迁移。
        if self._schema_version == 3:
            row = await (
                await db.execute("SELECT version FROM context_schema WHERE singleton=1")
            ).fetchone()
            if row is not None and row[0] == 4:
                self._schema_version = 4
        return self._schema_version == 4

    async def load_turn(self, agent_name: str, turn_id: str) -> aiosqlite.Row | None:
        """按 Agent 读取单个持久轮次。"""
        db = await self._ensure_db()
        if not await self._has_turn_schema(db):
            return None
        return await (
            await db.execute(
                "SELECT * FROM turns WHERE agent_name=? AND turn_id=?", (agent_name, turn_id)
            )
        ).fetchone()

    async def list_turns(
        self, agent_name: str, session_id: str | None, status: str | None, limit: int
    ) -> list[aiosqlite.Row]:
        """查询最近的轮次，可按会话及状态过滤。"""
        db = await self._ensure_db()
        if not await self._has_turn_schema(db):
            return []
        where = "agent_name=?"
        params: list[str | int] = [agent_name]
        if session_id is not None:
            where += " AND session_id=?"
            params.append(session_id)
        if status is not None:
            where += " AND status=?"
            params.append(status)
        return list(
            await db.execute_fetchall(
                f"SELECT * FROM turns WHERE {where} ORDER BY opened_at DESC, turn_id DESC LIMIT ?",
                (*params, limit),
            )
        )

    async def load_hitl_request(
        self, agent_name: str | None, promise_id: str
    ) -> aiosqlite.Row | None:
        """按 Agent 和 promise 查审批的当前或历史结果。"""
        db = await self._ensure_db()
        if not await self._has_turn_schema(db):
            return None
        return await (
            await db.execute(
                "SELECT * FROM hitl_requests WHERE promise_id=? AND (? IS NULL OR agent_name=?)",
                (promise_id, agent_name, agent_name),
            )
        ).fetchone()

    async def list_pending_hitl(
        self, agent_name: str, session_id: str | None
    ) -> list[aiosqlite.Row]:
        """按创建顺序列出 Agent 尚待审批的请求。"""
        db = await self._ensure_db()
        if not await self._has_turn_schema(db):
            return []
        return list(
            await (
                await db.execute(
                    "SELECT * FROM hitl_requests WHERE agent_name=? AND status='pending' "
                    "AND (? IS NULL OR session_id=?) ORDER BY created_at, promise_id",
                    (agent_name, session_id, session_id),
                )
            ).fetchall()
        )

    async def load_trajectory_catalog(self) -> dict[str, Any]:
        """读取当前 Core 分区内全部可见会话轨迹摘要。

        只由 Core 内部的读路径使用；聚合 agent/session/branch/node 后返回
        给 ``sessions.trajectories``，避免服务面逐个 agent 查询。
        """
        agents = await self.list_agents()
        trajectories: list[dict[str, Any]] = []
        for agent_name in agents:
            catalog = await self.load_session_catalog(agent_name)
            branches_by_session: dict[str, list[dict[str, Any]]] = {}
            for branch in catalog["branches"]:
                branches_by_session.setdefault(str(branch["session_id"]), []).append(branch)
            for session in catalog["sessions"]:
                session_id = str(session["session_id"])
                branch_id = str(session.get("active_branch_id") or "")
                if not branch_id:
                    candidates = branches_by_session.get(session_id, [])
                    branch_id = str(candidates[0]["branch_id"]) if candidates else ""
                if not branch_id:
                    continue
                history = await self.load_branch_history(
                    agent_name,
                    session_id,
                    branch_id,
                    limit=-1,
                )
                if history is None:
                    continue
                _, nodes = history
                if not nodes:
                    continue
                serialized = [serialize_node(node) for node in nodes]
                trajectories.append(
                    {
                        "session_id": session_id,
                        "agent_id": agent_name,
                        "branch_id": branch_id,
                        "title": self._trajectory_title(serialized)
                        or str(session.get("name") or "未命名轨迹"),
                        "node_count": len(serialized),
                        "started_at": str(session.get("created_at") or ""),
                        "updated_at": str(serialized[-1].get("timestamp") or ""),
                        "ability_names": sorted(
                            {
                                str(name)
                                for node in serialized
                                for name in (node.get("ability_names") or [])
                                if name
                            }
                        ),
                    }
                )
        return {"trajectories": trajectories}

    async def load_session_catalog(self, agent_name: str) -> dict[str, Any]:
        """读取实体的会话目录，不加载所有历史节点。"""
        db = await self._ensure_db()
        if not self._context_schema_present:
            return {"active_session_id": None, "sessions": [], "branches": []}
        meta = await (
            await db.execute(
                "SELECT active_session_id FROM chain_meta WHERE agent_name=?", (agent_name,)
            )
        ).fetchone()
        sessions = await (
            await db.execute(
                "SELECT * FROM sessions WHERE agent_name=? AND lifecycle!='deleted' "
                "ORDER BY created_at, session_id",
                (agent_name,),
            )
        ).fetchall()
        branches = await (
            await db.execute(
                "SELECT b.* FROM branches b JOIN sessions s ON s.session_id=b.session_id "
                "WHERE s.agent_name=? AND s.lifecycle!='deleted' "
                "AND b.lifecycle!='deleted' ORDER BY b.created_at, b.branch_id",
                (agent_name,),
            )
        ).fetchall()
        return {
            "active_session_id": meta[0] if meta else None,
            "sessions": [
                serialize_action_session(deserialize_action_session(self._session_row_to_dict(row)))
                for row in sessions
            ],
            "branches": [
                serialize_branch(deserialize_branch(self._branch_row_to_dict(row)))
                for row in branches
            ],
        }

    async def _load_catalog_rows(
        self, agent_name: str
    ) -> tuple[str, tuple[Any, ...], tuple[Any, ...]] | None:
        """读取 active_session_id、sessions 与 branches（不碰 nodes）。"""
        db = await self._ensure_db()
        if not self._context_schema_present:
            return None
        meta_cursor = await db.execute(
            "SELECT active_session_id FROM chain_meta WHERE agent_name = ?", (agent_name,)
        )
        meta = await meta_cursor.fetchone()
        if meta is None:
            return None
        session_cursor = await db.execute(
            """
            SELECT session_id, agent_name, name, root_node_id, active_branch_id,
                   lifecycle, origin_agent_name, origin_session_id, origin_node_id,
                   system_prompt, created_at, metadata
            FROM sessions WHERE agent_name = ? ORDER BY created_at, session_id
            """,
            (agent_name,),
        )
        sessions = tuple(
            deserialize_action_session(self._session_row_to_dict(row))
            for row in await session_cursor.fetchall()
        )
        session_ids = [session.session_id for session in sessions]
        if session_ids:
            placeholders = ", ".join("?" for _ in session_ids)
            branch_cursor = await db.execute(
                f"""
                SELECT branch_id, session_id, name, head_node_id, lifecycle,
                       parent_branch_id, fork_point_node_id, created_at, metadata
                FROM branches WHERE session_id IN ({placeholders})
                ORDER BY created_at, branch_id
                """,
                tuple(session_ids),
            )
            branches = tuple(
                deserialize_branch(self._branch_row_to_dict(row))
                for row in await branch_cursor.fetchall()
            )
        else:
            branches = ()
        return str(meta["active_session_id"]), sessions, branches

    async def load_checkpoint(
        self,
        agent_name: str,
        *,
        snapshot_payloads: SnapshotPayloads = "all",
    ) -> ContextCheckpoint | None:
        """从 SQLite 加载 Agent 的 多会话 checkpoint。

        Args:
            agent_name: Agent 名称
            snapshot_payloads: 快照载荷投影策略（见 PersistenceBackend）。
        """
        catalog = await self._load_catalog_rows(agent_name)
        if catalog is None:
            return None
        active_session_id, sessions, branches = catalog
        db = await self._ensure_db()
        await self._has_turn_schema(db)
        node_columns = _projected_node_columns(snapshot_payloads, self._schema_version)
        node_cursor = await db.execute(
            f"SELECT {node_columns} FROM nodes WHERE agent_name = ? "
            "ORDER BY session_id, iteration, timestamp",
            (agent_name,),
        )
        nodes = tuple(
            deserialize_node(self._row_to_dict(row)) for row in await node_cursor.fetchall()
        )
        return ContextCheckpoint(
            agent_name=agent_name,
            active_session_id=active_session_id,
            sessions=sessions,
            branches=branches,
            nodes=nodes,
        )

    async def load_branch_head(
        self, agent_name: str, session_id: str, branch_id: str
    ) -> str | None:
        """按归属精确读取分支头节点 ID，包含软删除的会话和分支。"""
        db = await self._ensure_db()
        if not self._context_schema_present:
            return None
        async with db.execute(
            "SELECT b.head_node_id FROM branches b "
            "JOIN sessions s ON s.session_id=b.session_id "
            "JOIN chain_meta c ON c.agent_name=s.agent_name "
            "WHERE b.branch_id=? AND s.session_id=? AND s.agent_name=?",
            (branch_id, session_id, agent_name),
        ) as cursor:
            row = await cursor.fetchone()
        return (row[0] or None) if row is not None else None

    async def load_branch_history(
        self, agent_name: str, session_id: str, branch_id: str, *, limit: int
    ) -> tuple[str, list[ContextNode]] | None:
        """在同一快照按指定分支的 Head 回溯节点，限制持久层读取窗口。"""
        db = await self._ensure_db()
        if not self._context_schema_present:
            return None
        await self._has_turn_schema(db)
        columns = _projected_node_columns("boundaries", self._schema_version)
        rows = await db.execute_fetchall(
            f"""
            WITH RECURSIVE target AS (
                SELECT c.active_session_id, b.head_node_id FROM chain_meta c
                JOIN sessions s ON s.agent_name=c.agent_name AND s.session_id=?
                JOIN branches b ON b.session_id=s.session_id
                    AND b.branch_id=COALESCE(NULLIF(?, ''), s.active_branch_id)
                WHERE c.agent_name=?
            ), ancestors(node_id) AS (
                SELECT head_node_id FROM target
                UNION
                SELECT n.parent_id FROM ancestors a JOIN nodes n ON n.id=a.node_id
                WHERE n.agent_name=? AND n.session_id=? AND n.parent_id IS NOT NULL
                LIMIT ?
            )
            SELECT target.active_session_id, target.head_node_id, {columns}
            FROM target LEFT JOIN ancestors ON TRUE
            LEFT JOIN nodes n ON n.id=ancestors.node_id AND n.agent_name=? AND n.session_id=?
            """,
            (
                session_id,
                branch_id,
                agent_name,
                agent_name,
                session_id,
                min(limit, 2**63 - 1) if limit > 0 else -1,
                agent_name,
                session_id,
            ),
        )
        if not rows:
            return None
        chain = ActionChain(agent_name=agent_name, session_id=session_id)
        for row in rows:
            if row["id"] is not None:
                chain.ingest_node(deserialize_node(self._row_to_dict(row)))
        head = rows[0]["head_node_id"]
        return rows[0]["active_session_id"], chain.get_history_from(head)

    async def has_checkpoint(self, agent_name: str) -> bool:
        """判断 Agent 是否存在 checkpoint（单条索引查询，不加载节点）。"""
        db = await self._ensure_db()
        if not self._context_schema_present:
            return False
        cursor = await db.execute(
            "SELECT 1 FROM chain_meta WHERE agent_name = ? LIMIT 1", (agent_name,)
        )
        return await cursor.fetchone() is not None

    async def load_chain_meta(self, agent_name: str) -> ContextChainMeta | None:
        """只读取 Session/Branch 目录与 active 指针，不加载任何节点。"""
        catalog = await self._load_catalog_rows(agent_name)
        if catalog is None:
            return None
        active_session_id, sessions, branches = catalog
        return ContextChainMeta(
            agent_name=agent_name,
            active_session_id=active_session_id,
            sessions=sessions,
            branches=branches,
        )

    async def list_node_ids(self, agent_name: str) -> set[str]:
        """返回 Agent 已持久化的节点 ID 集合。"""
        db = await self._ensure_db()
        if not self._context_schema_present:
            return set()
        cursor = await db.execute("SELECT id FROM nodes WHERE agent_name = ?", (agent_name,))
        return {row["id"] for row in await cursor.fetchall()}

    async def load_node(self, agent_name: str, node_id: str) -> ContextNode | None:
        """按节点 ID 读取单个节点（不加载整条链）。

        供 API 读面的「单节点」端点使用：事件只带资源引用后，
        消费方需要一次精确读取，不能为此加载整个 checkpoint。

        Args:
            agent_name: Agent 分区键（实际写入的是稳定 Agent ID）
            node_id: 节点标识

        Returns:
            反序列化后的节点；不存在或库无 schema 时返回 ``None``
        """
        db = await self._ensure_db()
        if not self._context_schema_present:
            return None
        await self._has_turn_schema(db)
        cursor = await db.execute(
            f"SELECT {_projected_node_columns('all', self._schema_version)} FROM nodes "
            "WHERE agent_name = ? AND id = ?",
            (agent_name, node_id),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return deserialize_node(self._row_to_dict(row))

    async def delete_checkpoint(self, agent_name: str) -> None:
        """在单个事务中删除指定 Agent 的完整 v2 checkpoint。"""
        async with self.transaction() as db:
            await db.execute("DELETE FROM chain_meta WHERE agent_name = ?", (agent_name,))
            await db.execute("DELETE FROM nodes WHERE agent_name = ?", (agent_name,))
            await db.execute("DELETE FROM sessions WHERE agent_name = ?", (agent_name,))
            await db.execute("DELETE FROM agents WHERE agent_name = ?", (agent_name,))

    async def list_agents(self) -> list[str]:
        """列出所有有持久化数据的 agent 名称。

        Returns:
            agent 名称列表（按字母排序）
        """
        db = await self._ensure_db()
        cursor = await db.execute("SELECT agent_name FROM agents ORDER BY agent_name")
        rows = await cursor.fetchall()
        return [row["agent_name"] for row in rows]

    # ----------------------------------------------------------------
    # 内部辅助
    # ----------------------------------------------------------------

    @staticmethod
    def _trajectory_title(nodes: list[dict[str, Any]]) -> str:
        """从序列化节点里取第一条用户文本作为目录标题。"""
        for node in nodes:
            for message in node.get("messages_delta") or []:
                if message.get("role") != "user":
                    continue
                blocks = message.get("content_blocks") or []
                text = " ".join(
                    str(block.get("text") or "") for block in blocks if block.get("type") == "text"
                ).strip()
                if text:
                    return text[:160]
        return ""

    @staticmethod
    def _session_row_to_dict(row: aiosqlite.Row) -> dict[str, Any]:
        """将 sessions 行转为 dict，仅在 SQL 参数边界执行一次 JSON 解码。"""
        return {
            "session_id": row["session_id"],
            "agent_name": row["agent_name"],
            "name": row["name"],
            "root_node_id": row["root_node_id"],
            "active_branch_id": row["active_branch_id"],
            "lifecycle": row["lifecycle"],
            "origin_agent_name": row["origin_agent_name"],
            "origin_session_id": row["origin_session_id"],
            "origin_node_id": row["origin_node_id"],
            "system_prompt": row["system_prompt"],
            "created_at": row["created_at"],
            "metadata": json.loads(row["metadata"]) if row["metadata"] else {},
        }

    @staticmethod
    def _branch_row_to_dict(row: aiosqlite.Row) -> dict[str, Any]:
        """将 branches 行转为 dict，仅在 SQL 参数边界执行一次 JSON 解码。"""
        return {
            "branch_id": row["branch_id"],
            "session_id": row["session_id"],
            "name": row["name"],
            "head_node_id": row["head_node_id"],
            "lifecycle": row["lifecycle"],
            "parent_branch_id": row["parent_branch_id"],
            "fork_point_node_id": row["fork_point_node_id"],
            "created_at": row["created_at"],
            "metadata": json.loads(row["metadata"]) if row["metadata"] else {},
        }

    @staticmethod
    def _row_to_dict(row: aiosqlite.Row) -> dict[str, Any]:
        """将数据库行转换为 dict，反序列化 JSON 字段。

        使用列名访问（而非硬编码索引），提高可维护性。

        Args:
            row: aiosqlite 查询结果行（需启用 row_factory）

        Returns:
            反序列化后的 dict，兼容 serialize_node 输出格式
        """
        return {
            "id": row["id"],
            "parent_id": row["parent_id"],
            "agent_name": row["agent_name"],
            "session_id": row["session_id"],
            "created_on_branch_id": row["created_on_branch_id"],
            "turn_id": (row["turn_id"] or "") if "turn_id" in row.keys() else "",
            "timestamp": row["timestamp"],
            "iteration": row["iteration"],
            "is_snapshot": bool(row["is_snapshot"]),
            "ability_names": json.loads(row["ability_names"]),
            "agent_state": json.loads(row["agent_state"]),
            "messages_delta": json.loads(row["messages_delta"]),
            "messages_snapshot": json.loads(row["messages_snapshot"])
            if row["messages_snapshot"] is not None
            else None,
            "action_results": json.loads(row["action_results"]),
            "metadata": json.loads(row["metadata"]),
        }
