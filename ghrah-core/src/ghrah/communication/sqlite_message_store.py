# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""SQLite 消息存储、独占所有权及领取事务。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator, Callable, Collection, Coroutine, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from functools import partial
from math import floor
from pathlib import Path
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

import aiosqlite

from ghrah.communication.delivery_queue import (
    QUEUED_SQL,
    blocker_joins,
    blocker_reason_sql,
    display_state,
    find_blocker,
    has_turns,
    needs_delivery_repair,
    pending_turn_input_ids,
    release_turn_inputs,
    release_unowned_inline_waits,
    settle_stranded_deliveries,
    settle_terminal_turns,
    settle_turn_deliveries,
    settle_turn_opener,
)
from ghrah.communication.storage import (
    CommittedIteration,
    DeliveryClaim,
    DeliveryClaimCancelled,
    DeliveryClaimError,
    DeliveryExecution,
    DeliveryProgress,
    DeliveryRecord,
    DeliveryRecoveryProbe,
    DeliveryRepairError,
    DeliveryState,
    FinalDeliveryResult,
    MessageKind,
    MessageRecord,
    MessageSubmission,
    OutboundPreparation,
    PreparedMessage,
    RecoveredDelivery,
    ResumeCheckpoint,
    RoomProjection,
    SavedDeliveryResult,
    ScheduledRun,
    ScheduledTask,
    TurnInput,
)
from ghrah.context import recovery, turn
from ghrah.context.persistence.changes import ContextChanges
from ghrah.context.persistence.serialization import deserialize_action_results
from ghrah.context.persistence.sqlite_backend import SqliteBackend
from ghrah.context.persistence.sqlite_read import SqliteReadDomain, StorageScopeMismatchError
from ghrah.context.persistence.sqlite_turn_store import SqliteTurnStore
from ghrah.context.turn_pause import PauseCheckpoint, PauseMode

_SCOPE_COLUMN = "project_id"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mm_meta (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    project_id TEXT NOT NULL,
    version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS mm_messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    sender_id TEXT NOT NULL,
    content TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('request', 'notification', 'response')),
    reply_to TEXT REFERENCES mm_messages(message_id),
    idempotency_key TEXT NOT NULL,
    payload TEXT NOT NULL,
    accepted_at REAL NOT NULL,
    origin_node_id TEXT,
    sender_session_id TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    external_sender INTEGER NOT NULL DEFAULT 0,
    UNIQUE (sender_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS mm_deliveries (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT NOT NULL UNIQUE,
    message_id TEXT NOT NULL REFERENCES mm_messages(message_id),
    recipient_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN ('pending', 'processing', 'completed', 'failed', 'interrupted')
    ),
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    consumed_node_id TEXT,
    consumed_session_id TEXT,
    target_session_id TEXT,
    target_branch_id TEXT,
    blocked_reason TEXT,
    last_node_id TEXT,
    resume_requested INTEGER NOT NULL DEFAULT 0,
    turn_id TEXT,
    delivery_policy TEXT NOT NULL DEFAULT 'queue' CHECK (delivery_policy IN ('inject','queue')),
    parked INTEGER NOT NULL DEFAULT 0,
    parked_reason TEXT,
    UNIQUE (message_id, recipient_id)
);
CREATE INDEX IF NOT EXISTS mm_inbox ON mm_deliveries(recipient_id, seq);
CREATE INDEX IF NOT EXISTS mm_replies ON mm_messages(reply_to, seq);
CREATE TABLE IF NOT EXISTS mm_room_projections (
    message_id TEXT PRIMARY KEY REFERENCES mm_messages(message_id),
    completed INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE INDEX IF NOT EXISTS mm_room_projection_pending ON mm_room_projections(completed)
    WHERE completed=0;
CREATE TABLE IF NOT EXISTS mm_inline_waits (
    message_id TEXT PRIMARY KEY REFERENCES mm_messages(message_id),
    parent_delivery_id TEXT NOT NULL REFERENCES mm_deliveries(delivery_id),
    state TEXT NOT NULL CHECK(state IN ('waiting','consumed','released'))
);
CREATE INDEX IF NOT EXISTS mm_inline_waits_waiting ON mm_inline_waits(parent_delivery_id)
    WHERE state='waiting';
CREATE TABLE IF NOT EXISTS mm_delivery_results (
    delivery_id TEXT PRIMARY KEY REFERENCES mm_deliveries(delivery_id),
    content TEXT NOT NULL,
    result_node_id TEXT,
    recorded_at REAL NOT NULL,
    content_blocks TEXT
);
CREATE TABLE IF NOT EXISTS mm_scheduled_tasks (
    task_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    anchor_branch_id TEXT NOT NULL,
    anchor_node_id TEXT NOT NULL,
    next_run_at REAL,
    content TEXT NOT NULL,
    interval_seconds INTEGER CHECK (interval_seconds > 0)
);
CREATE INDEX IF NOT EXISTS mm_scheduled_due ON mm_scheduled_tasks(next_run_at)
    WHERE next_run_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS mm_scheduled_runs (
    message_id TEXT PRIMARY KEY REFERENCES mm_messages(message_id),
    task_id TEXT NOT NULL REFERENCES mm_scheduled_tasks(task_id),
    scheduled_at REAL NOT NULL,
    UNIQUE (task_id, scheduled_at)
);
"""
_DELIVERY_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_deliveries_turn ON mm_deliveries(turn_id)",
    "CREATE INDEX IF NOT EXISTS mm_session_order ON mm_deliveries"
    "(recipient_id,target_session_id,seq)",
    "CREATE INDEX IF NOT EXISTS mm_delivery_candidates ON mm_deliveries"
    "(recipient_id,target_session_id,seq) "
    "WHERE state='pending' AND blocked_reason IS NULL AND parked=0",
    "CREATE INDEX IF NOT EXISTS mm_delivery_unfinished ON mm_deliveries(seq,delivery_id) "
    "WHERE state!='completed'",
    "CREATE INDEX IF NOT EXISTS mm_bound_inflight ON mm_deliveries(turn_id) "
    "WHERE turn_id IS NOT NULL AND state IN ('pending','processing')",
    "CREATE INDEX IF NOT EXISTS mm_unbound_processing ON mm_deliveries(state) "
    "WHERE state='processing' AND turn_id IS NULL",
)


async def _has_message_scope(
    db: aiosqlite.Connection,
    allow_uninitialized: bool,
    *,
    scope_id: str,
) -> bool:
    """校验消息库归属。只有独立链库可以缺少消息归属标记。"""
    tables = await db.execute_fetchall(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mm_meta'"
    )
    if not tables:
        return False
    rows = await db.execute_fetchall(f"SELECT {_SCOPE_COLUMN} FROM mm_meta WHERE singleton=1")
    if not rows and allow_uninitialized:
        return False
    if not rows or rows[0][0] != scope_id:
        raise StorageScopeMismatchError("mailbox_project_mismatch")
    return True


def sqlite_message_reads(
    db_path: str | Path,
    scope_id: str,
    *,
    immutable: bool = False,
) -> SqliteReadDomain:
    """把消息表的既有归属标记接入链和消息只读快照。"""
    return SqliteReadDomain(
        db_path,
        scope_id,
        check_scope=partial(_has_message_scope, scope_id=scope_id),
        immutable=immutable,
    )


class SqliteDeliverySettlement:
    """在轮次宿主事务内结算投递。

    对外只暴露 :class:`~ghrah.context.turn_store.DeliverySettlement` 协议；
    同域的 :class:`SqliteTurnStore` 在已持有的事务内调用 ``*_in_transaction`` 方法。
    """

    __slots__ = ("_store",)

    def __init__(self, store: SqliteMessageStore) -> None:
        self._store = store

    def shares_storage_with(self, store: SqliteTurnStore) -> bool:
        """校验轮次与投递结算属于同一个受管存储实例。"""
        return store is self._store

    async def converge(
        self,
        *,
        turn_id: str,
        opener_delivery_id: str | None,
        opener_state: str,
        opener_error: str,
        terminal_state: str,
    ) -> int:
        async with self._store.transaction() as db:
            return await self.converge_in_transaction(
                db,
                turn_id=turn_id,
                opener_delivery_id=opener_delivery_id,
                opener_state=opener_state,
                opener_error=opener_error,
                terminal_state=terminal_state,
            )

    async def release_inputs(self, *, turn_id: str, opener_delivery_id: str | None) -> list[str]:
        async with self._store.transaction() as db:
            return await self.release_inputs_in_transaction(
                db, turn_id=turn_id, opener_delivery_id=opener_delivery_id
            )

    async def pending_inputs(self, *, turn_id: str, opener_delivery_id: str | None) -> list[str]:
        async with self._store.transaction() as db:
            return await self.pending_inputs_in_transaction(
                db, turn_id=turn_id, opener_delivery_id=opener_delivery_id
            )

    @staticmethod
    async def converge_in_transaction(
        db: aiosqlite.Connection,
        *,
        turn_id: str,
        opener_delivery_id: str | None,
        opener_state: str,
        opener_error: str,
        terminal_state: str,
    ) -> int:
        """在轮次宿主事务内收敛开轮投递并释放未消费注入。"""
        await settle_turn_opener(
            db,
            turn_id=turn_id,
            opener_delivery_id=opener_delivery_id,
            state=opener_state,
            error=opener_error,
        )
        if opener_delivery_id is not None:
            await release_unowned_inline_waits(db, parent_delivery_id=opener_delivery_id)
        released = await settle_turn_deliveries(
            db,
            turn_id=turn_id,
            opener_delivery_id=opener_delivery_id,
            terminal_state=terminal_state,
        )
        return len(released)

    @staticmethod
    async def release_inputs_in_transaction(
        db: aiosqlite.Connection, *, turn_id: str, opener_delivery_id: str | None
    ) -> list[str]:
        return await release_turn_inputs(db, turn_id=turn_id, opener_delivery_id=opener_delivery_id)

    @staticmethod
    async def pending_inputs_in_transaction(
        db: aiosqlite.Connection, *, turn_id: str, opener_delivery_id: str | None
    ) -> list[str]:
        return await pending_turn_input_ids(
            db, turn_id=turn_id, opener_delivery_id=opener_delivery_id
        )


class SqliteMessageStore(SqliteTurnStore):
    """管理一个 SQLite 消息存储域的写连接和原子操作。"""

    def __init__(
        self,
        db_path: str | Path,
        scope_id: str,
        *,
        adopt_legacy_chain: bool = False,
        immutable_reads: bool = False,
    ) -> None:
        self.db_path = Path(db_path).resolve()
        self.scope_id = scope_id
        self._adopt_legacy_chain = adopt_legacy_chain
        self._immutable_reads = immutable_reads
        self.reads = sqlite_message_reads(self.db_path, scope_id, immutable=immutable_reads)
        self.lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self.connection: aiosqlite.Connection | None = None
        self._owner: sqlite3.Connection | None = None
        self._closing = False
        self._execution_token = object()
        self._context_writer = SqliteBackend(self.db_path)
        self._context_writer.bind_write_domain(self.transaction, lambda: self.connection, self)
        self._settlement = SqliteDeliverySettlement(self)

    @property
    def delivery_settlement(self) -> SqliteDeliverySettlement:
        """本存储域的投递结算能力，供轮次事务在同事务内调用。"""
        return self._settlement

    def context_backend(self, _agent_config: object = None) -> SqliteBackend:
        """为本域的 Agent 建立上下文存储，并挂载同域的轮次存储。"""
        backend = SqliteBackend(self.db_path, run_id=self._context_writer.run_id)
        backend.bind_write_domain(self.transaction, lambda: self.connection, self)
        return backend

    def validate_context_backend(self, backend: object) -> None:
        """复核上下文是否可以参加本域事务。"""
        if (
            not isinstance(backend, SqliteBackend)
            or backend.db_path.resolve() != self.db_path
            or backend.read_only
        ):
            raise ValueError("Atomic receive requires a same-file SqliteBackend")
        if isinstance(backend.turn_store, SqliteMessageStore) and backend.turn_store is not self:
            raise ValueError("Atomic receive requires a same-domain SqliteBackend")
        backend.bind_write_domain(self.transaction, lambda: self.connection, self)

    async def _apply_chain_changes(self, db: aiosqlite.Connection, changes: ContextChanges) -> None:
        """在消息存储的事务内写入链增量。"""
        await self._context_writer.apply_changes_in_transaction(db, changes)

    async def _check_startup_metadata(self, db: aiosqlite.Connection) -> None:
        """在任何 DDL 前确认持久归属和可接受的版本。"""
        try:
            claimed = await _has_message_scope(db, True, scope_id=self.scope_id)
        except StorageScopeMismatchError as exc:
            raise ValueError("Message database scope/schema mismatch") from exc
        if claimed:
            rows = await db.execute_fetchall("SELECT version FROM mm_meta WHERE singleton=1")
            if not rows or rows[0][0] not in range(1, 9):
                raise ValueError("Message database scope/schema mismatch")
        elif not self._adopt_legacy_chain:
            rows = await db.execute_fetchall(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='context_schema'"
            )
            if rows:
                raise ValueError("Unscoped legacy chain database requires explicit adoption")

    async def open(self, *, prepare_context: bool) -> None:
        """取得独占所有权，初始化并恢复消息库。"""
        async with self._lifecycle_lock:
            await self._open(prepare_context=prepare_context)

    async def _open(self, *, prepare_context: bool) -> None:
        if self._immutable_reads:
            raise RuntimeError("An immutable runtime database cannot start a writer")
        if self.connection is not None or self._owner is not None:
            raise RuntimeError("MessageManager is already open")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            links = self.db_path.stat().st_nlink
        except FileNotFoundError:
            links = 1
        if links != 1:
            raise ValueError("Managed SQLite database requires a single file path")
        owner = sqlite3.connect(str(self.db_path) + ".owner", timeout=0, isolation_level=None)
        try:
            owner.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            owner.close()
            raise RuntimeError("Message database already has an active manager") from exc
        self._owner = owner
        self._closing = False
        try:
            self._execution_token = object()
            self.connection = await aiosqlite.connect(self.db_path, isolation_level=None)
            self.connection.row_factory = aiosqlite.Row
            await self._check_startup_metadata(self.connection)
            await self.connection.execute("PRAGMA journal_mode=WAL")
            await self.connection.execute("PRAGMA synchronous=NORMAL")
            await self.connection.execute("PRAGMA foreign_keys=ON")
            await self.connection.execute("PRAGMA busy_timeout=5000")
            async with self.transaction() as db:
                await self._check_startup_metadata(db)
                if prepare_context:
                    await self._context_writer.initialize_in_transaction(db)
                for statement in _SCHEMA.strip().rstrip(";").split(";"):
                    await db.execute(statement)
                await db.execute("INSERT OR IGNORE INTO mm_meta VALUES (1, ?, 8)", (self.scope_id,))
                for table, column in (
                    ("mm_messages", "origin_node_id"),
                    ("mm_deliveries", "consumed_node_id"),
                    ("mm_deliveries", "consumed_session_id"),
                    ("mm_messages", "sender_session_id"),
                    ("mm_deliveries", "target_session_id"),
                    ("mm_deliveries", "blocked_reason"),
                    ("mm_deliveries", "last_node_id"),
                ):
                    columns = await (await db.execute(f"PRAGMA table_info({table})")).fetchall()
                    if column not in {item[1] for item in columns}:
                        await db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
                columns = await (await db.execute("PRAGMA table_info(mm_deliveries)")).fetchall()
                if "resume_requested" not in {item[1] for item in columns}:
                    await db.execute(
                        "ALTER TABLE mm_deliveries ADD COLUMN resume_requested "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                columns = await (await db.execute("PRAGMA table_info(mm_messages)")).fetchall()
                names = {item[1] for item in columns}
                if "metadata" not in names:
                    await db.execute(
                        "ALTER TABLE mm_messages ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'"
                    )
                if "external_sender" not in names:
                    await db.execute(
                        "ALTER TABLE mm_messages ADD COLUMN external_sender "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                columns = await (
                    await db.execute("PRAGMA table_info(mm_delivery_results)")
                ).fetchall()
                if "content_blocks" not in {item[1] for item in columns}:
                    await db.execute(
                        "ALTER TABLE mm_delivery_results ADD COLUMN content_blocks TEXT"
                    )
                projection_columns = await (
                    await db.execute("PRAGMA table_info(mm_room_projections)")
                ).fetchall()
                if "attempts" not in {item[1] for item in projection_columns}:
                    await db.execute(
                        "ALTER TABLE mm_room_projections ADD COLUMN attempts "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                delivery_columns = await (
                    await db.execute("PRAGMA table_info(mm_deliveries)")
                ).fetchall()
                names = {column[1] for column in delivery_columns}
                for name, definition in (
                    ("target_branch_id", "TEXT"),
                    ("turn_id", "TEXT"),
                    (
                        "delivery_policy",
                        "TEXT NOT NULL DEFAULT 'queue' "
                        "CHECK (delivery_policy IN ('inject','queue'))",
                    ),
                    ("parked", "INTEGER NOT NULL DEFAULT 0"),
                    ("parked_reason", "TEXT"),
                ):
                    if name not in names:
                        await db.execute(
                            f"ALTER TABLE mm_deliveries ADD COLUMN {name} {definition}"
                        )
                await db.execute(
                    "UPDATE mm_deliveries SET target_branch_id=message_id "
                    "WHERE target_branch_id IS NULL "
                    "AND message_id IN (SELECT message_id FROM mm_scheduled_runs)"
                )
                if "target_branch_id" not in names:
                    await self._backfill_scheduled_reply_routes(db)
                for statement in _DELIVERY_INDEXES:
                    await db.execute(statement)
                await db.execute("UPDATE mm_meta SET version=8 WHERE singleton=1")
                # 已持久终态的首条投递先按该终态收敛，再归一进程遗留的处理状态。
                await settle_terminal_turns(db)
                await db.execute(
                    "UPDATE mm_deliveries SET state='interrupted', error=? "
                    "WHERE state='processing' AND NOT EXISTS "
                    "(SELECT 1 FROM mm_delivery_results r "
                    "WHERE r.delivery_id=mm_deliveries.delivery_id)",
                    ("Previous process stopped before durable completion",),
                )
                with_turns = await self._has_turn_schema(db)
                if with_turns and not prepare_context:
                    await db.execute(
                        "INSERT OR IGNORE INTO runs (run_id) VALUES (?)",
                        (self._context_writer.run_id,),
                    )
                preserve_aborted = (
                    " AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.turn_id=mm_deliveries.turn_id "
                    "AND t.status='aborted')"
                    if with_turns
                    else ""
                )
                # 已被消费但没有落最终结果的投递：agent 已经执行过，重跑可能重复副作用。
                # 旧路径按「已消费即完成」收尾；已裁定执行丢失的检查点仍可显式续跑。
                await db.execute(
                    "UPDATE mm_deliveries SET state='completed', error=? "
                    "WHERE state='interrupted' AND consumed_node_id IS NOT NULL "
                    "AND COALESCE(error,'') NOT IN ('turn_missing','worker_lost') "
                    "AND NOT EXISTS (SELECT 1 FROM mm_delivery_results r "
                    "WHERE r.delivery_id=mm_deliveries.delivery_id)" + preserve_aborted,
                    ("recovered: consumed before durable completion",),
                )
                if with_turns:
                    await recovery.mark_crash_scenes(db)
                    await turn.normalize_open_turns(db, now=datetime.now(UTC).isoformat())
                    await settle_terminal_turns(db)
                await release_unowned_inline_waits(db)
        except BaseException:
            self.stop_accepting()
            await self._wait_for_close(self._close_resources)
            raise

    def stop_accepting(self) -> None:
        """停止接收新事务，连接仍供中断收敛使用。"""
        self._closing = True

    async def close(self) -> None:
        """释放写连接和独占锁。"""
        self.stop_accepting()
        await self._wait_for_close(self._close_serialized)

    async def _close_serialized(self) -> None:
        async with self._lifecycle_lock:
            self.stop_accepting()
            await self._close_resources()

    @staticmethod
    async def _wait_for_close(close: Callable[[], Coroutine[None, None, None]]) -> None:
        task = asyncio.create_task(close())
        cancelled = False
        while True:
            try:
                await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                if task.cancelled():
                    raise
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def _close_resources(self) -> None:
        async with self.lock:
            if self.connection is not None:
                await self.connection.close()
                self.connection = None
            if self._owner is not None:
                self._owner.close()
                self._owner = None

    def require_connection(self) -> aiosqlite.Connection:
        """为尚未迁移的 SQLite 操作借用写连接。"""
        if self.connection is None or self._closing:
            raise RuntimeError("MessageManager is not open")
        return self.connection

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """在本域的独占写连接上执行一次事务。"""
        async with self.lock:
            db = self.require_connection()
            try:
                await db.execute("BEGIN IMMEDIATE")
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    # ── 读查询（MessageQuery）──

    def require_open(self) -> None:
        """未打开或正在关闭时立即报错。"""
        self.require_connection()

    async def read_message(self, message_id: str) -> MessageRecord:
        """按 ID 读取消息及其接收者集合。"""
        async with self.lock:
            return await self._read_message(self.require_connection(), message_id)

    async def list_deliveries(self, message_id: str) -> tuple[DeliveryRecord, ...]:
        """读取一条消息各接收者的投递与结果引用。"""
        async with self.lock:
            rows = await (
                await self.require_connection().execute(
                    "SELECT d.*, r.delivery_id AS result_id, r.result_node_id "
                    "FROM mm_messages m LEFT JOIN mm_deliveries d ON d.message_id=m.message_id "
                    "LEFT JOIN mm_delivery_results r ON r.delivery_id=d.delivery_id "
                    "WHERE m.message_id=? ORDER BY d.seq",
                    (message_id,),
                )
            ).fetchall()
        if not rows:
            raise KeyError(message_id)
        return tuple(self.delivery_record(row) for row in rows if row["delivery_id"] is not None)

    async def list_replies(self, message_id: str) -> tuple[MessageRecord, ...]:
        """按原请求读取各响应者的持久回复。"""
        async with self.lock:
            db = self.require_connection()
            await self._read_message(db, message_id)
            rows = await (
                await db.execute(
                    "SELECT message_id FROM mm_messages WHERE reply_to=? ORDER BY seq",
                    (message_id,),
                )
            ).fetchall()
            return tuple([await self._read_message(db, row[0]) for row in rows])

    async def queue_blocker(self, delivery_id: str) -> DeliveryRecord | None:
        """读取同会话尚未收敛的前序投递及其阻塞原因。"""
        async with self.lock:
            row = await find_blocker(self.require_connection(), delivery_id)
        return self.delivery_record(row) if row is not None else None

    async def has_active_turn(self, agent_id: str) -> bool:
        """该 Agent 是否已有持久活动轮次。"""
        async with self.lock:
            db = self.require_connection()
            return await has_turns(db) and await turn.has_active_turn(db, agent_id)

    async def require_active_turn(self, turn_id: str) -> None:
        """在存储锁内确认轮次仍持有执行权。"""
        async with self.lock:
            await turn.require_active(self.require_connection(), turn_id)

    async def load_turn_inputs(self, turn_id: str) -> tuple[TurnInput, ...]:
        """按受理顺序读取本轮尚未消费的注入，不修改投递。"""
        async with self.lock:
            rows = await (
                await self.require_connection().execute(
                    "SELECT d.delivery_id, d.target_session_id, m.message_id, m.content, "
                    "m.sender_id, m.external_sender, m.metadata FROM mm_deliveries d "
                    "JOIN turns t ON t.turn_id=d.turn_id "
                    "JOIN mm_messages m ON m.message_id=d.message_id "
                    "WHERE d.turn_id=? AND t.status IN ('open','waiting_hitl') "
                    "AND json_extract(t.metadata, '$.pause.checkpoint') IS NULL "
                    "AND d.state='pending' AND d.consumed_node_id IS NULL "
                    "AND d.delivery_policy='inject' AND d.blocked_reason IS NULL AND d.parked=0 "
                    "ORDER BY d.seq",
                    (turn_id,),
                )
            ).fetchall()
        return tuple(
            TurnInput(
                delivery_id=row["delivery_id"],
                message_id=row["message_id"],
                target_session_id=row["target_session_id"],
                content=row["content"],
                sender_id=row["sender_id"],
                external_sender=bool(row["external_sender"]),
                metadata=json.loads(row["metadata"]),
            )
            for row in rows
        )

    async def has_injected_peer(self, message_id: str) -> bool:
        """是否存在绑定到他人轮次的注入投递（因此没有独立回复）。"""
        async with self.lock:
            row = await (
                await self.require_connection().execute(
                    "SELECT 1 FROM mm_deliveries d JOIN turns t ON t.turn_id=d.turn_id "
                    "WHERE d.message_id=? AND d.delivery_policy='inject' "
                    "AND d.delivery_id IS NOT t.opener_delivery_id LIMIT 1",
                    (message_id,),
                )
            ).fetchone()
        return row is not None

    async def inline_wait_is_active(self, message_id: str, parent_delivery_id: str) -> bool:
        """同步等待是否仍处于 waiting。"""
        async with self.lock:
            row = await (
                await self.require_connection().execute(
                    "SELECT 1 FROM mm_inline_waits "
                    "WHERE message_id=? AND parent_delivery_id=? AND state='waiting'",
                    (message_id, parent_delivery_id),
                )
            ).fetchone()
        return row is not None

    async def is_final_hitl_request(self, promise_id: str) -> bool:
        """从域内只读快照确认已裁定的审批请求。"""
        async with self.reads.chain_snapshot() as (reader, _):
            row = await reader.load_hitl_request(None, promise_id) if reader else None
        return row is not None and row["status"] != "pending"

    async def pending_room_projections(self, limit: int) -> tuple[RoomProjection, ...]:
        """读取待确认的 Room 投影及其已失败次数。"""
        async with self.lock:
            rows = await (
                await self.require_connection().execute(
                    "SELECT message_id, attempts FROM mm_room_projections "
                    "WHERE completed=0 ORDER BY rowid LIMIT ?",
                    (limit,),
                )
            ).fetchall()
        return tuple(RoomProjection(row[0], int(row[1] or 0)) for row in rows)

    async def complete_room_projection(self, message_id: str) -> None:
        """标记 Room 投影已确认。"""
        async with self.transaction() as db:
            await db.execute(
                "UPDATE mm_room_projections SET completed=1, error=NULL WHERE message_id=?",
                (message_id,),
            )

    async def record_room_projection_failure(
        self, message_id: str, *, attempts: int, error: str, exhausted: bool
    ) -> None:
        """记录一次投影失败；耗尽后标记终结，保留最后原因。"""
        async with self.transaction() as db:
            await db.execute(
                "UPDATE mm_room_projections SET attempts=?, error=?, completed=? "
                "WHERE message_id=?",
                (attempts, error, 1 if exhausted else 0, message_id),
            )

    async def list_session_agent_ids(self) -> frozenset[str] | None:
        """从链库 sessions 表重建身份集合；无该表时返回 None。"""
        async with self.lock:
            db = self.require_connection()
            exists = await (
                await db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'"
                )
            ).fetchone()
            if exists is None:
                return None
            rows = await (await db.execute("SELECT DISTINCT agent_name FROM sessions")).fetchall()
        return frozenset(row[0] for row in rows)

    async def claim_delivery(
        self,
        agent_id: str,
        *,
        session_aware: bool,
        session_routing: bool,
        require_turns: bool,
    ) -> DeliveryClaim | None:
        """重查队首、恢复资格和会话归属，提交后返回领取结果。"""
        delivery_id = None
        try:
            async with self.transaction() as db:
                with_turns = await self.dispatch_turn_schema(db, require_turns=require_turns)
                row = await (
                    await db.execute(
                        self._next_delivery_sql(with_turns),
                        (agent_id,),
                    )
                ).fetchone()
                if (
                    row is None
                    or row["state"] != DeliveryState.PENDING.value
                    or (
                        not (row["resume_requested"] or row["pause_metadata"])
                        and (row["turn_id"] is not None or row["consumed_node_id"] is not None)
                    )
                ):
                    return None
                delivery_id = row["delivery_id"]
                record = await self._read_message(db, row["message_id"])
                target_session = row["target_session_id"]
                resume_node = None
                checkpoint = None
                if row["pause_metadata"]:
                    pause = json.loads(row["pause_metadata"])
                    paused = await self._turn_delivery(db, agent_id, row["turn_id"])
                    assert paused is not None
                    try:
                        if not session_aware:
                            raise ValueError("atomic_receiver_required")
                        checkpoint = await self._paused_checkpoint(db, paused, pause)
                    except ValueError as exc:
                        pause.pop("resume", None)
                        pause["resume_error"] = str(exc)
                        await self._write_pause(db, row["turn_id"], pause)
                        return None
                elif row["resume_requested"]:
                    resume_node, reason = await self._resume_checkpoint(db, row)
                    if reason or not session_aware:
                        await db.execute(
                            "UPDATE mm_deliveries SET state='interrupted', "
                            "resume_requested=0, error=? "
                            "WHERE delivery_id=?",
                            (reason or "atomic_receiver_required", delivery_id),
                        )
                        await release_unowned_inline_waits(db, parent_delivery_id=delivery_id)
                        return None
                    target_session = resume_node["session_id"]
                if target_session is None and session_routing:
                    await db.execute(
                        "UPDATE mm_deliveries SET blocked_reason='legacy_session_unassigned' "
                        "WHERE delivery_id=?",
                        (delivery_id,),
                    )
                    return None
                if target_session is not None:
                    reason = None
                    if not session_aware:
                        reason = "receiver_cannot_route_session"
                    elif await self._session_status(db, agent_id, target_session) != "open":
                        reason = "target_session_unavailable"
                    elif (
                        row["target_branch_id"] is not None
                        and (
                            row["target_branch_id"] != row["message_id"] or resume_node is not None
                        )
                        and not await self._branch_is_open(
                            db, target_session, row["target_branch_id"]
                        )
                    ):
                        reason = "target_branch_unavailable"
                    if reason:
                        await db.execute(
                            "UPDATE mm_deliveries SET blocked_reason=? WHERE delivery_id=?",
                            (reason, delivery_id),
                        )
                        return None
                turn_id = None
                if checkpoint is not None:
                    turn_id = row["turn_id"]
                    await self._write_pause(
                        db,
                        turn_id,
                        {
                            "attempt": pause["attempt"],
                            "resumed": True,
                            "execution_attempt": row["attempts"] + 1,
                        },
                    )
                    await db.execute(
                        "UPDATE turns SET status='open', waiting_since=NULL WHERE turn_id=?",
                        (turn_id,),
                    )
                elif target_session is not None and resume_node is None:
                    now = datetime.now(UTC).isoformat()
                    await turn.normalize_open_turns(
                        db, agent_name=agent_id, session_id=target_session, now=now
                    )
                    turn_id = uuid4().hex
                    target_branch = row["target_branch_id"]
                    anchor = None
                    if target_branch == record.message_id:
                        async with db.execute(
                            "SELECT task.anchor_node_id FROM mm_scheduled_runs run "
                            "JOIN mm_scheduled_tasks task ON task.task_id=run.task_id "
                            "WHERE run.message_id=?",
                            (record.message_id,),
                        ) as cursor:
                            anchor = await cursor.fetchone()
                    await turn.insert_turn_placeholder(
                        db,
                        turn.ActiveTurn(turn_id, agent_id, target_session, delivery_id, "mm"),
                        opened_at=now,
                        branch_id=target_branch,
                        base_node_id=anchor[0] if anchor is not None else None,
                    )
                await db.execute(
                    "UPDATE mm_deliveries SET state='processing', "
                    "attempts=attempts+1, resume_requested=0, turn_id=? "
                    "WHERE delivery_id=?",
                    (turn_id, delivery_id),
                )
                return DeliveryClaim(
                    execution=DeliveryExecution(
                        delivery_id=delivery_id,
                        agent_id=agent_id,
                        attempt=row["attempts"] + 1,
                        turn_id=turn_id,
                        domain_token=self._execution_token,
                        checkpoint=checkpoint,
                    ),
                    message=record,
                    target_session_id=target_session,
                    target_branch_id=row["target_branch_id"],
                    resume=ResumeCheckpoint(
                        node_id=checkpoint.node_id,
                        session_id=target_session,
                        branch_id=checkpoint.branch_id,
                    )
                    if checkpoint is not None and row["consumed_node_id"] is not None
                    else ResumeCheckpoint(
                        node_id=resume_node["id"],
                        session_id=resume_node["session_id"],
                        branch_id=resume_node["created_on_branch_id"],
                    )
                    if resume_node is not None
                    else None,
                )
        except asyncio.CancelledError as exc:
            if delivery_id is not None:
                raise DeliveryClaimCancelled(delivery_id) from exc
            raise
        except Exception as exc:
            if delivery_id is not None:
                raise DeliveryClaimError(delivery_id, str(exc)) from exc
            raise

    async def has_claimable_delivery(self, agent_id: str, *, with_turns: bool) -> bool:
        """只读探测是否存在可领取候选。"""
        async with (
            self.lock,
            self.require_connection().execute(
                self._next_delivery_sql(with_turns), (agent_id,)
            ) as cursor,
        ):
            row = await cursor.fetchone()
        return row is not None and row["state"] == DeliveryState.PENDING.value

    async def _turn_delivery(
        self, db: aiosqlite.Connection, agent_id: str, turn_id: str | None
    ) -> aiosqlite.Row | None:
        return await (
            await db.execute(
                "SELECT t.*, d.delivery_id, d.state AS delivery_state, d.attempts, "
                "d.target_branch_id, d.target_session_id FROM turns t "
                "LEFT JOIN mm_deliveries d ON d.delivery_id=t.opener_delivery_id "
                "AND d.recipient_id=t.agent_name AND d.turn_id=t.turn_id "
                "WHERE t.agent_name=? AND ((? IS NULL AND d.state='processing') OR t.turn_id=?) "
                "ORDER BY t.opened_at DESC LIMIT 1",
                (agent_id, turn_id, turn_id),
            )
        ).fetchone()

    @staticmethod
    def _pause_receipt(row: aiosqlite.Row, status: str, pause: dict[str, Any]) -> dict:
        return {
            "status": status,
            "turn_id": row["turn_id"],
            "delivery_id": row["delivery_id"],
            "attempt": row["attempts"],
            "pause_attempt": pause.get("attempt"),
            "mode": pause.get("mode"),
            "checkpoint_node_id": pause.get("checkpoint", {}).get("node_id"),
        }

    async def _write_pause(
        self, db: aiosqlite.Connection, turn_id: str, pause: dict[str, Any]
    ) -> None:
        await db.execute(
            "UPDATE turns SET metadata=json_set(metadata, '$.pause', json(?)) WHERE turn_id=?",
            (json.dumps(pause, ensure_ascii=False, allow_nan=False), turn_id),
        )

    async def request_turn_pause(
        self, agent_id: str, turn_id: str | None, mode: PauseMode, attempt: int | None
    ) -> dict:
        """登记指定领取的暂停意图，保留原执行的提交资格直到收尾。"""
        async with self.transaction() as db:
            if not await self._has_turn_schema(db):
                return {"status": "idle"}
            row = await self._turn_delivery(db, agent_id, turn_id)
            if row is None:
                if turn_id is not None:
                    raise ValueError("turn_not_found")
                return {"status": "idle"}
            pause = json.loads(row["metadata"]).get("pause", {})
            if row["status"] in turn.TERMINAL_STATUSES:
                return self._pause_receipt(row, row["status"], pause)
            if attempt is not None and attempt != row["attempts"]:
                raise ValueError("turn_execution_changed")
            if pause.get("checkpoint"):
                status = "resume_queued" if pause.get("resume") else "paused"
                return self._pause_receipt(row, status, pause)
            if row["delivery_state"] != "processing":
                return {"status": "idle"}
            if pause.get("resumed") and attempt is None:
                raise ValueError("turn_execution_required")
            pause = {
                "attempt": row["attempts"],
                "mode": "hard" if pause.get("mode") == "hard" else mode,
            }
            await self._write_pause(db, row["turn_id"], pause)
            return self._pause_receipt(row, "pausing", pause)

    async def turn_pause_mode(self, execution: DeliveryExecution) -> PauseMode | None:
        """读取入口之前可能已经提交的暂停请求。"""
        async with self.lock:
            row = await self._turn_delivery(
                self.require_connection(), execution.agent_id, execution.turn_id
            )
            if row is None or row["turn_id"] != execution.turn_id:
                return None
            pause = json.loads(row["metadata"]).get("pause", {})
            return pause.get("mode") if pause.get("attempt") == execution.attempt else None

    async def suspend_delivery(
        self,
        execution: DeliveryExecution,
        checkpoint: PauseCheckpoint,
        changes: ContextChanges | None,
        consumed_deliveries: frozenset[str],
        inline_updates: Mapping[str, bool],
    ) -> None:
        """同事务提交可选节点、消费事实和原投递的挂起位置。"""
        async with self.transaction() as db:
            row = await self._turn_delivery(db, execution.agent_id, execution.turn_id)
            if row is None or row["delivery_id"] != execution.delivery_id:
                raise turn.TurnRevokedError("pause delivery no longer owns the turn")
            pause = json.loads(row["metadata"]).get("pause", {})
            if row["attempts"] != execution.attempt or pause.get("attempt") != execution.attempt:
                raise turn.TurnRevokedError("pause execution no longer owns the turn")
            await turn.require_active(db, row["turn_id"])
            if row["delivery_state"] != "processing":
                raise turn.TurnRevokedError("pause delivery is no longer processing")
            if changes is not None and changes.nodes:
                await self._commit_iteration(
                    db, execution, changes, (), consumed_deliveries, inline_updates
                )
            elif changes is not None:
                existing_branch = await (
                    await db.execute(
                        "SELECT 1 FROM branches WHERE branch_id=? AND session_id=?",
                        (checkpoint.branch_id, row["session_id"]),
                    )
                ).fetchone()
                if existing_branch is None:
                    await self._context_writer.apply_changes_in_transaction(db, changes)
            current_head = await (
                await db.execute(
                    "SELECT head_node_id FROM branches WHERE branch_id=? AND session_id=?",
                    (checkpoint.branch_id, row["session_id"]),
                )
            ).fetchone()
            if current_head is None or current_head[0] != checkpoint.node_id:
                raise turn.TurnRevokedError("pause checkpoint no longer owns the branch head")
            pause["checkpoint"] = asdict(checkpoint)
            await self._write_pause(db, row["turn_id"], pause)
            await db.execute(
                "UPDATE mm_deliveries SET state='pending', last_node_id=? WHERE delivery_id=?",
                (checkpoint.node_id, execution.delivery_id),
            )
            if pause["mode"] == "hard":
                await db.execute(
                    "UPDATE hitl_requests SET status='cancelled', resolved_at=? "
                    "WHERE turn_id=? AND status='pending'",
                    (datetime.now(UTC).isoformat(), row["turn_id"]),
                )
                await release_unowned_inline_waits(db, parent_delivery_id=execution.delivery_id)

    async def _paused_checkpoint(
        self, db: aiosqlite.Connection, row: aiosqlite.Row, pause: dict[str, Any]
    ) -> PauseCheckpoint:
        checkpoint = PauseCheckpoint(**pause["checkpoint"])
        branch = await (
            await db.execute(
                "SELECT b.head_node_id, b.lifecycle, s.lifecycle AS session_lifecycle, "
                "s.active_branch_id FROM branches b JOIN sessions s USING (session_id) "
                "WHERE b.branch_id=? AND b.session_id=? AND s.agent_name=?",
                (checkpoint.branch_id, row["session_id"], row["agent_name"]),
            )
        ).fetchone()
        if branch is None or branch["lifecycle"] != "open" or branch["session_lifecycle"] != "open":
            raise ValueError("session_or_branch_closed")
        if (
            branch["head_node_id"] != checkpoint.node_id
            or (row["target_branch_id"] or branch["active_branch_id"]) != checkpoint.branch_id
        ):
            raise ValueError("session_head_changed")
        return checkpoint

    async def request_turn_resume(self, agent_id: str, turn_id: str, attempt: int) -> dict:
        """预约原投递的继续，重试不会创建新的投递或执行代次。"""
        async with self.transaction() as db:
            if not await self._has_turn_schema(db):
                raise ValueError("turn_not_found")
            row = await self._turn_delivery(db, agent_id, turn_id)
            if row is None:
                raise ValueError("turn_not_found")
            pause = json.loads(row["metadata"]).get("pause", {})
            if row["status"] in turn.TERMINAL_STATUSES:
                return self._pause_receipt(row, row["status"], pause)
            if pause.get("attempt") != attempt:
                raise ValueError("turn_execution_changed")
            if pause.get("resumed"):
                return self._pause_receipt(row, "resumed", pause)
            if not pause.get("checkpoint"):
                return self._pause_receipt(row, "pausing", pause)
            await self._paused_checkpoint(db, row, pause)
            pause["resume"] = True
            await self._write_pause(db, turn_id, pause)
            return self._pause_receipt(row, "resume_queued", pause)

    async def commit_iteration(
        self,
        execution: DeliveryExecution,
        changes: ContextChanges,
        *,
        drafts: Sequence[PreparedMessage],
        consumed_deliveries: frozenset[str],
        inline_updates: Mapping[str, bool],
    ) -> CommittedIteration:
        """原子提交节点、输入消费、出站消息及同步等待变化。"""
        async with self.transaction() as db:
            return await self._commit_iteration(
                db, execution, changes, drafts, consumed_deliveries, inline_updates
            )

    async def _commit_iteration(
        self,
        db: aiosqlite.Connection,
        execution: DeliveryExecution,
        changes: ContextChanges,
        drafts: Sequence[PreparedMessage],
        consumed_deliveries: frozenset[str],
        inline_updates: Mapping[str, bool],
    ) -> CommittedIteration:
        if changes.agent_name != execution.agent_id or len(changes.nodes) != 1:
            raise ValueError("Atomic iteration must contain one node owned by the recipient")
        node = changes.nodes[0]
        delivery = await (
            await db.execute(
                "SELECT * FROM mm_deliveries WHERE delivery_id=?", (execution.delivery_id,)
            )
        ).fetchone()
        if delivery is None:
            raise KeyError(execution.delivery_id)
        self._require_execution(delivery, execution)
        if execution.turn_id:
            await turn.require_active(db, execution.turn_id)
        if delivery["state"] != DeliveryState.PROCESSING.value:
            raise RuntimeError("Delivery is no longer processing")
        if delivery["target_session_id"] is not None:
            if node.session_id != delivery["target_session_id"]:
                raise RuntimeError("Atomic node does not match frozen delivery session")
            await self._validate_session(db, execution.agent_id, node.session_id)
        head = await (
            await db.execute(
                "SELECT head_node_id FROM branches WHERE branch_id=? AND session_id=?",
                (node.created_on_branch_id, node.session_id),
            )
        ).fetchone()
        branch = changes.branches[0] if len(changes.branches) == 1 else None
        new_fork = False
        if head is None and branch is not None and branch.fork_point_node_id == node.parent_id:
            parent = await (
                await db.execute(
                    "SELECT 1 FROM branches WHERE branch_id=? AND session_id=?",
                    (branch.parent_branch_id, node.session_id),
                )
            ).fetchone()
            new_fork = parent is not None
        if not new_fork and (head is None or head[0] != node.parent_id):
            raise RuntimeError("Context branch head changed before atomic commit")
        compact = node.metadata.get("node_kind") == "compact"
        if compact and (node.messages_delta or node.ability_names != ["compact"] or drafts):
            raise ValueError("Compact commit must not consume input or publish outbound messages")
        if compact and consumed_deliveries:
            raise ValueError("Compact commit must not consume injected input")
        input_ids = {message.metadata.get("delivery_id") for message in node.messages_delta}
        if consumed_deliveries:
            if not delivery["turn_id"] or consumed_deliveries - input_ids:
                raise RuntimeError("Injected input is no longer consumable")
            cursor = await db.execute(
                "UPDATE mm_deliveries SET consumed_node_id=?, "
                "consumed_session_id=?, last_node_id=? "
                "WHERE delivery_id IN (SELECT value FROM json_each(?)) "
                "AND state='pending' AND consumed_node_id IS NULL AND turn_id=? "
                "AND recipient_id=? AND target_session_id=? AND delivery_policy='inject' "
                "AND COALESCE(blocked_reason,'')='' AND parked=0",
                (
                    node.id,
                    node.session_id,
                    node.id,
                    json.dumps(list(consumed_deliveries)),
                    delivery["turn_id"],
                    execution.agent_id,
                    node.session_id,
                ),
            )
            if cursor.rowcount != len(consumed_deliveries):
                raise RuntimeError("Injected input is no longer consumable")
        if delivery["turn_id"] and node.turn_id != delivery["turn_id"]:
            raise RuntimeError("Atomic node does not match the delivery turn")
        await self._context_writer.apply_changes_in_transaction(db, changes)
        if delivery["consumed_node_id"] is None and not compact:
            if not any(
                message.metadata.get("delivery_id") == execution.delivery_id
                for message in node.messages_delta
            ):
                raise RuntimeError("First atomic iteration must include the input delivery")
            await db.execute(
                "UPDATE mm_deliveries SET consumed_node_id=?, consumed_session_id=? "
                "WHERE delivery_id=?",
                (node.id, node.session_id, execution.delivery_id),
            )
        if delivery["turn_id"]:
            await turn.backfill_start(db, node)
        for draft in drafts:
            message_id = await self.insert_message(
                db,
                draft.sender_id,
                draft.recipient_ids,
                draft.content,
                draft.kind,
                draft.idempotency_key,
                None,
                draft.message_id,
                node.id,
                draft.sender_session_id,
                dict(draft.target_sessions),
                draft.metadata,
            )
            if draft.metadata.get("inline_reply"):
                await db.execute(
                    "INSERT OR IGNORE INTO mm_inline_waits VALUES (?, ?, 'waiting')",
                    (message_id, execution.delivery_id),
                )
        for request_id, consumed in inline_updates.items():
            cursor = await db.execute(
                "UPDATE mm_inline_waits SET state=? "
                "WHERE message_id=? AND parent_delivery_id=? AND state='waiting'",
                ("consumed" if consumed else "released", request_id, execution.delivery_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Inline wait is no longer reserved by this execution")
            if consumed:
                await db.execute(
                    "UPDATE mm_deliveries SET state='completed', consumed_node_id=?, "
                    "consumed_session_id=?, last_node_id=? WHERE message_id IN "
                    "(SELECT message_id FROM mm_messages WHERE reply_to=?) AND recipient_id=? "
                    "AND state='pending' AND turn_id IS NULL AND consumed_node_id IS NULL",
                    (node.id, node.session_id, node.id, request_id, execution.agent_id),
                )
        await db.execute(
            "UPDATE mm_deliveries SET last_node_id=? WHERE delivery_id=?",
            (node.id, execution.delivery_id),
        )
        return CommittedIteration(
            node_id=node.id, input_consumed=delivery["consumed_node_id"] is not None or not compact
        )

    async def save_final_result(
        self, execution: DeliveryExecution, result: FinalDeliveryResult
    ) -> SavedDeliveryResult:
        """确认执行归属，并在第一段事务保存结果与轮次终态。"""
        delivery_id = execution.delivery_id
        node_id = result.node_id
        if node_id is None:
            # 原子接收可能已经完成两段持久收尾，回调返回时只需确认其结果。
            async with (
                self.lock,
                self.require_connection().execute(
                    "SELECT d.recipient_id, d.attempts, d.turn_id, r.content FROM mm_deliveries d "
                    "JOIN mm_delivery_results r ON r.delivery_id=d.delivery_id "
                    "WHERE d.delivery_id=? AND d.state='completed'",
                    (delivery_id,),
                ) as cursor,
            ):
                completed = await cursor.fetchone()
            if completed is not None:
                self._require_execution(completed, execution)
                if completed["content"] != result.content:
                    raise ValueError("Final result conflicts with the durable result")
                return SavedDeliveryResult(needs_completion=False)
        # 最终结果一旦落库，后续操作只重试事务，不再调用模型或工具。
        async with self.transaction() as db:
            delivery = await (
                await db.execute("SELECT * FROM mm_deliveries WHERE delivery_id=?", (delivery_id,))
            ).fetchone()
            if delivery is None:
                raise KeyError(delivery_id)
            self._require_execution(delivery, execution)
            existing = await (
                await db.execute(
                    "SELECT * FROM mm_delivery_results WHERE delivery_id=?", (delivery_id,)
                )
            ).fetchone()
            if existing is not None:
                if existing["content"] != result.content or (
                    node_id is not None and existing["result_node_id"] != node_id
                ):
                    raise ValueError("Final result conflicts with the durable result")
            else:
                if delivery["turn_id"]:
                    await turn.require_active(db, delivery["turn_id"])
                if delivery["state"] != DeliveryState.PROCESSING.value:
                    raise RuntimeError("Only processing deliveries may record a final result")
                if delivery["consumed_node_id"] is not None and node_id is None:
                    raise ValueError("Atomic final result requires a context node reference")
                if node_id is not None:
                    node = await (
                        await db.execute(
                            "SELECT agent_name, session_id FROM nodes WHERE id=?", (node_id,)
                        )
                    ).fetchone()
                    if node is None or (node[0], node[1]) != (
                        delivery["recipient_id"],
                        delivery["consumed_session_id"],
                    ):
                        raise ValueError(
                            "Final result node does not belong to the consumed session"
                        )
                await db.execute(
                    "INSERT INTO mm_delivery_results "
                    "(delivery_id, content, result_node_id, recorded_at, content_blocks) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        delivery_id,
                        result.content,
                        node_id,
                        time.time(),
                        json.dumps(result.content_blocks)
                        if result.content_blocks is not None
                        else None,
                    ),
                )
            closed = None
            if delivery["turn_id"] and existing is None:
                closed = await turn.close_turn(
                    db,
                    turn_id=delivery["turn_id"],
                    status="closed",
                    closing_kind="completed",
                    end_node_id=node_id or delivery["last_node_id"],
                    closed_at=datetime.now(UTC).isoformat(),
                )
                await settle_turn_deliveries(
                    db,
                    turn_id=delivery["turn_id"],
                    opener_delivery_id=delivery_id,
                    terminal_state="completed",
                )
        return SavedDeliveryResult(
            needs_completion=True,
            turn_closure=turn.ordinary_closure(turn.turn_record(closed) if closed else None),
        )

    async def finish_delivery(self, delivery_id: str) -> str | None:
        """仅凭持久结果写回复并完成投递，返回需要通知的原消息 ID。"""
        async with self.transaction() as db:
            row = await (
                await db.execute(
                    "SELECT d.state, d.message_id, d.recipient_id, d.target_session_id, "
                    "d.consumed_session_id, d.turn_id, d.last_node_id, "
                    "r.content, r.result_node_id, r.content_blocks "
                    "FROM mm_deliveries d JOIN mm_delivery_results r "
                    "ON r.delivery_id=d.delivery_id WHERE d.delivery_id=?",
                    (delivery_id,),
                )
            ).fetchone()
            if row is None:
                raise RuntimeError("No durable final result to complete")
            if row["state"] == DeliveryState.COMPLETED.value:
                return None
            if row["turn_id"] and await has_turns(db):
                closed = await turn.close_turn(
                    db,
                    turn_id=row["turn_id"],
                    status="closed",
                    closing_kind="completed",
                    end_node_id=row["result_node_id"] or row["last_node_id"],
                    closed_at=datetime.now(UTC).isoformat(),
                )
                if closed is not None:
                    await settle_turn_deliveries(
                        db,
                        turn_id=row["turn_id"],
                        opener_delivery_id=delivery_id,
                        terminal_state="completed",
                    )
            message = await self._read_message(db, row["message_id"])
            if message.kind == MessageKind.REQUEST:
                # 从已提交节点读回生成关联；恢复收尾仍可重建，不依赖进程内预览。
                generation_id = None
                if row["result_node_id"] is not None:
                    # 路由/恢复收尾节点可能不调用模型；只在本轮祖先中找最近生成。
                    nodes = await db.execute_fetchall(
                        "WITH RECURSIVE lineage(id, parent_id, turn_id, metadata, depth) AS ("
                        " SELECT id, parent_id, turn_id, metadata, 0 FROM nodes WHERE id=?"
                        " UNION ALL"
                        " SELECT n.id, n.parent_id, n.turn_id, n.metadata, l.depth + 1"
                        " FROM nodes n JOIN lineage l ON n.id=l.parent_id"
                        " WHERE n.turn_id=l.turn_id"
                        ") SELECT metadata FROM lineage ORDER BY depth",
                        (row["result_node_id"],),
                    )
                    for node in nodes:
                        generation_id = (json.loads(node[0]).get("response_metadata") or {}).get(
                            "generation_id"
                        )
                        if isinstance(generation_id, str) and generation_id:
                            break
                reply_id = await self.insert_message(
                    db,
                    row["recipient_id"],
                    (message.sender_id,),
                    row["content"],
                    MessageKind.RESPONSE,
                    f"response:{delivery_id}",
                    message.message_id,
                    origin_node_id=row["result_node_id"],
                    sender_session_id=row["target_session_id"] or row["consumed_session_id"],
                    target_sessions=(
                        {message.sender_id: message.sender_session_id}
                        if message.sender_session_id is not None
                        else None
                    ),
                    target_branch_id=await self._scheduled_reply_branch(db, message),
                    metadata={
                        **(
                            {"room_data": {"generation_id": generation_id}}
                            if isinstance(generation_id, str) and generation_id
                            else {}
                        ),
                        **(
                            {"content_blocks": json.loads(row["content_blocks"])}
                            if row["content_blocks"]
                            else {}
                        ),
                        **{
                            k: v
                            for k, v in message.metadata.items()
                            if k in ("room_id", "room_ids")
                        },
                        **(
                            {"room_projection": True}
                            if message.metadata.get("room_id") or message.metadata.get("room_ids")
                            else {}
                        ),
                    },
                )
                if message.external_sender or message.metadata.get("return_reply"):
                    await db.execute(
                        "UPDATE mm_deliveries SET state='completed' WHERE message_id=?", (reply_id,)
                    )
            await db.execute(
                "UPDATE mm_deliveries SET state='completed', error=NULL WHERE delivery_id=?",
                (delivery_id,),
            )
            await release_unowned_inline_waits(db, parent_delivery_id=delivery_id)
        return row["message_id"]

    async def unfinished_completions(self) -> tuple[str, ...]:
        """列出有持久结果但尚待收尾的投递。"""
        async with self.lock:
            rows = await (
                await self.require_connection().execute(
                    "SELECT d.delivery_id FROM mm_deliveries d "
                    "CROSS JOIN mm_delivery_results r ON d.delivery_id=r.delivery_id "
                    "WHERE d.state != 'completed' ORDER BY d.seq"
                )
            ).fetchall()
        return tuple(row[0] for row in rows)

    def _require_execution(self, delivery: aiosqlite.Row, execution: DeliveryExecution) -> None:
        if (
            execution.domain_token is not self._execution_token
            or delivery["recipient_id"] != execution.agent_id
            or delivery["attempts"] != execution.attempt
            or delivery["turn_id"] != execution.turn_id
        ):
            raise turn.TurnRevokedError("Delivery execution no longer owns the claim")

    async def probe_delivery_recovery(
        self, workers: Collection[str], *, require_turns: bool, check_repair: bool
    ) -> DeliveryRecoveryProbe:
        """只读探测。空闲队列无需进入恢复写事务。"""
        async with self.lock:
            db = self.require_connection()
            with_turns = await self.dispatch_turn_schema(db, require_turns=require_turns)
            needs_repair = check_repair and await needs_delivery_repair(
                db, with_turns=with_turns, workers=workers
            )
        return DeliveryRecoveryProbe(with_turns, needs_repair)

    async def repair_deliveries(
        self, workers: Collection[str], *, require_turns: bool
    ) -> tuple[RecoveredDelivery, ...]:
        """在同一写事务复核无主投递、轮次终态和回复预约。"""
        try:
            async with self.transaction() as db:
                with_turns = await self.dispatch_turn_schema(db, require_turns=require_turns)
                await settle_terminal_turns(db)
                settled = await settle_stranded_deliveries(
                    db,
                    with_turns=with_turns,
                    workers=workers,
                    now=datetime.now(UTC).isoformat(),
                )
                await release_unowned_inline_waits(db)
        except sqlite3.Error as exc:
            raise DeliveryRepairError(str(exc)) from exc
        return tuple(
            RecoveredDelivery(row["message_id"], row["recipient_id"], closure)
            for row, closure in settled
        )

    async def record_failure(
        self,
        delivery_id: str,
        state: DeliveryState,
        error: str,
        *,
        session_unavailable: bool = False,
        execution: DeliveryExecution | None = None,
    ) -> RecoveredDelivery | None:
        """保存执行失败或中断。关闭期间保留写连接供 worker 收敛。"""
        async with self.lock:
            db = self.connection
            if db is None:
                return None
            try:
                await db.execute("BEGIN IMMEDIATE")
                delivery = await (
                    await db.execute(
                        "SELECT turn_id, last_node_id, consumed_node_id, message_id, "
                        "recipient_id, attempts, EXISTS (SELECT 1 FROM mm_delivery_results r "
                        "WHERE r.delivery_id=d.delivery_id) AS result_ready "
                        "FROM mm_deliveries d WHERE delivery_id=?",
                        (delivery_id,),
                    )
                ).fetchone()
                if delivery is not None and execution is not None:
                    self._require_execution(delivery, execution)
                if delivery is None or delivery["result_ready"]:
                    await db.rollback()
                    return None
                if delivery["turn_id"]:
                    async with db.execute(
                        "SELECT status, opener_delivery_id, metadata FROM turns WHERE turn_id=?",
                        (delivery["turn_id"],),
                    ) as cursor:
                        stored = await cursor.fetchone()
                    if (
                        stored is not None
                        and turn.execution_status(stored, json.loads(stored["metadata"]))
                        == "paused"
                    ):
                        await db.rollback()
                        return None
                    if stored is not None and stored["status"] == "aborted":
                        await SqliteDeliverySettlement.converge_in_transaction(
                            db,
                            turn_id=delivery["turn_id"],
                            opener_delivery_id=stored["opener_delivery_id"],
                            opener_state="interrupted",
                            opener_error="aborted_by_user",
                            terminal_state="interrupted",
                        )
                        await db.commit()
                        return RecoveredDelivery(
                            delivery["message_id"], delivery["recipient_id"], None
                        )
                blocked = (
                    session_unavailable
                    and delivery is not None
                    and delivery["consumed_node_id"] is None
                )
                if blocked:
                    await db.execute(
                        "UPDATE mm_deliveries SET state='pending', turn_id=NULL, "
                        "blocked_reason='target_session_unavailable', error=?, "
                        "resume_requested=0 WHERE delivery_id=?",
                        (error, delivery_id),
                    )
                else:
                    # 领取事务回滚后投递仍为 pending；必须在这里终结，
                    # 否则调度器会反复领取同一行形成热循环。
                    await db.execute(
                        "UPDATE mm_deliveries SET state=?, error=?, resume_requested=0 "
                        "WHERE delivery_id=? AND state IN ('processing', 'pending')",
                        (state.value, error, delivery_id),
                    )
                closed = None
                if delivery is not None and delivery["turn_id"]:
                    # session 不可用不是业务失败：即使输入已消费（投递按既有
                    # 语义记 failed），轮次也收敛为 interrupted，避免终态语义混淆。
                    failed = (
                        state == DeliveryState.FAILED and not blocked and not session_unavailable
                    )
                    closed = await turn.close_turn(
                        db,
                        turn_id=delivery["turn_id"],
                        status="failed" if failed else "interrupted",
                        closing_kind="error" if failed else "cancelled",
                        end_node_id=delivery["last_node_id"],
                        closed_at=datetime.now(UTC).isoformat(),
                    )
                    await settle_turn_deliveries(
                        db,
                        turn_id=delivery["turn_id"],
                        opener_delivery_id=delivery_id,
                        terminal_state="failed" if failed else "interrupted",
                    )
                await release_unowned_inline_waits(db, parent_delivery_id=delivery_id)
                await db.commit()
                if delivery is None:
                    return None
                return RecoveredDelivery(
                    delivery["message_id"],
                    delivery["recipient_id"],
                    turn.ordinary_closure(turn.turn_record(closed) if closed else None),
                )
            except BaseException:
                await db.rollback()
                raise

    async def cancel_delivery(self, delivery_id: str) -> str:
        """取消尚未领取的排队投递，保留显式重试入口。"""
        async with self.transaction() as db:
            cursor = await db.execute(
                "UPDATE mm_deliveries SET state='interrupted', error='cancelled_by_user', "
                "blocked_reason=NULL WHERE delivery_id=? AND state='pending' AND turn_id IS NULL "
                "AND consumed_node_id IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM mm_delivery_results r "
                "WHERE r.delivery_id=mm_deliveries.delivery_id) RETURNING message_id",
                (delivery_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise ValueError("delivery_not_cancelable")
        return row["message_id"]

    async def retry_delivery(self, delivery_id: str) -> None:
        """显式重试失败或中断投递；调用方须确认重复副作用风险。"""
        async with self.transaction() as db:
            cursor = await db.execute(
                "UPDATE mm_deliveries SET state='pending', error=NULL, turn_id=NULL "
                "WHERE delivery_id=? AND state IN ('failed', 'interrupted') "
                "AND consumed_node_id IS NULL "
                "AND blocked_reason IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM mm_delivery_results r "
                "WHERE r.delivery_id=mm_deliveries.delivery_id)",
                (delivery_id,),
            )
            if cursor.rowcount != 1:
                raise ValueError("Delivery is missing or not retryable")

    async def delivery_progress(self, delivery_id: str) -> DeliveryProgress:
        """查询消费与最后提交节点，说明当前是否可申请续跑。"""
        async with self.lock:
            db = self.require_connection()
            row = await (
                await db.execute(
                    "SELECT d.*, r.delivery_id AS result_id, r.result_node_id "
                    "FROM mm_deliveries d LEFT JOIN mm_delivery_results r "
                    "ON r.delivery_id=d.delivery_id WHERE d.delivery_id=?",
                    (delivery_id,),
                )
            ).fetchone()
            if row is None:
                raise KeyError(delivery_id)
            checkpoint, reason = await self._resume_checkpoint(db, row)
        delivery = self.delivery_record(row)
        if row["result_id"] is not None:
            reason = "final_result_already_saved"
        elif row["blocked_reason"]:
            reason = row["blocked_reason"]
        elif row["state"] not in ("failed", "interrupted"):
            reason = "delivery_not_interrupted"
        return DeliveryProgress(
            delivery,
            checkpoint["created_on_branch_id"] if checkpoint else None,
            checkpoint["iteration"] if checkpoint else None,
            reason,
        )

    async def request_resume(
        self,
        delivery_id: str,
        *,
        expected_last_node_id: str,
        recipient_busy: Callable[[str], bool],
    ) -> None:
        """复核持久检查点与回复归属，并在同一事务预约显式续跑。"""
        async with self.transaction() as db:
            row = await (
                await db.execute("SELECT * FROM mm_deliveries WHERE delivery_id=?", (delivery_id,))
            ).fetchone()
            if row is None:
                raise KeyError(delivery_id)
            if row["state"] not in ("failed", "interrupted") or row["blocked_reason"]:
                raise ValueError("Delivery is not an unblocked interrupted execution")
            if row["last_node_id"] != expected_last_node_id:
                raise ValueError("Expected checkpoint does not match delivery progress")
            result = await (
                await db.execute(
                    "SELECT 1 FROM mm_delivery_results WHERE delivery_id=?", (delivery_id,)
                )
            ).fetchone()
            if result is not None:
                raise ValueError("Final result already saved; recover completion instead")
            checkpoint, reason = await self._resume_checkpoint(db, row)
            if reason:
                raise ValueError(f"Cannot resume: {reason}")
            assert checkpoint is not None
            if recipient_busy(row["recipient_id"]):
                raise ValueError("Recipient still has an active worker")
            if request_ids := self._checkpoint_inline_requests(checkpoint):
                # 与续跑申请同事务认领回复，普通邮箱领取也必须通过写事务。
                await db.execute(
                    "UPDATE mm_inline_waits SET state='waiting' WHERE parent_delivery_id=? "
                    "AND state='released' AND message_id IN (SELECT value FROM json_each(?))",
                    (delivery_id, json.dumps(request_ids)),
                )
            await db.execute(
                "UPDATE mm_deliveries SET state='pending', resume_requested=1, error=NULL "
                "WHERE delivery_id=?",
                (delivery_id,),
            )

    async def unblock_delivery(self, delivery_id: str) -> None:
        """目标会话恢复开放后解除阻塞，保留原归属，不自动改投其他会话。"""
        async with self.transaction() as db:
            row = await (
                await db.execute("SELECT * FROM mm_deliveries WHERE delivery_id=?", (delivery_id,))
            ).fetchone()
            if row is None or not row["blocked_reason"] or row["consumed_node_id"] is not None:
                raise ValueError("Delivery is not a resumable blocked input")
            await self._validate_session(db, row["recipient_id"], row["target_session_id"])
            if (
                row["target_branch_id"] is not None
                and row["target_branch_id"] != row["message_id"]
                and not await self._branch_is_open(
                    db, row["target_session_id"], row["target_branch_id"]
                )
            ):
                raise ValueError("Delivery branch is missing or not open")
            await db.execute(
                "UPDATE mm_deliveries SET state='pending', blocked_reason=NULL, error=NULL "
                "WHERE delivery_id=?",
                (delivery_id,),
            )

    def _message_id(self, sender: str, key: str) -> str:
        """使预检和受理为同一幂等键发出相同的未落库消息 ID。"""
        identity = json.dumps(["ghrah-message", self.scope_id, sender, key])
        return uuid5(NAMESPACE_URL, identity).hex

    async def prepare_outbound(self, submission: MessageSubmission) -> OutboundPreparation:
        """只读解析会话路由并校验已有受理，返回可用于迭代提交的草稿。"""
        async with self.lock:
            db = self.require_connection()
            source, routes, existing_id = await self._resolve_sessions(
                db,
                submission.sender_id,
                submission.recipient_ids,
                submission.idempotency_key,
                submission.sender_session_id,
                submission.target_sessions,
                session_routing=submission.session_routing,
            )
            if existing_id is not None:
                existing = await self._read_message(db, existing_id)
                if existing.metadata != dict(submission.metadata or {}):
                    raise ValueError("Idempotency key conflicts with accepted metadata")
                if (existing.recipient_ids, existing.content, existing.kind) != (
                    submission.recipient_ids,
                    submission.content,
                    submission.kind,
                ):
                    raise ValueError("Idempotency key conflicts with an accepted payload")
        return OutboundPreparation(
            draft=PreparedMessage(
                existing_id or self._message_id(submission.sender_id, submission.idempotency_key),
                submission.sender_id,
                submission.recipient_ids,
                submission.content,
                submission.kind,
                submission.idempotency_key,
                source,
                tuple(sorted(routes.items())),
                dict(submission.metadata or {}),
            ),
            already_accepted=existing_id is not None,
        )

    async def accept_message(self, submission: MessageSubmission) -> MessageRecord:
        """在同一事务冻结路由、受理消息并绑定符合条件的输入。"""
        sender_id = submission.sender_id
        targets = submission.recipient_ids
        idempotency_key = submission.idempotency_key
        target_sessions = submission.target_sessions
        delivery_policy = submission.delivery_policy
        await_reply = submission.await_reply
        supplied = dict(target_sessions or {})
        if set(supplied) - set(targets):
            raise ValueError("target_sessions contains a non-recipient")
        async with self.transaction() as db:
            if submission.external_sender:
                source_session = None
                existing = await (
                    await db.execute(
                        "SELECT message_id FROM mm_messages "
                        "WHERE sender_id=? AND idempotency_key=?",
                        (sender_id, idempotency_key),
                    )
                ).fetchone()
                routes = {}
                if existing:
                    rows = await (
                        await db.execute(
                            "SELECT recipient_id, target_session_id FROM mm_deliveries "
                            "WHERE message_id=?",
                            (existing[0],),
                        )
                    ).fetchall()
                    routes = {row[0]: row[1] for row in rows}
                    if any(routes.get(target) != session for target, session in supplied.items()):
                        raise ValueError("Idempotency key conflicts with target session")
                else:
                    for target in targets:
                        session = (target_sessions or {}).get(
                            target
                        ) or await self._default_session(db, target)
                        await self._validate_session(
                            db,
                            target,
                            session,
                            allow_unavailable=delivery_policy == "inject" and not await_reply,
                        )
                        routes[target] = session
            else:
                source_session, routes, _ = await self._resolve_sessions(
                    db,
                    sender_id,
                    targets,
                    idempotency_key,
                    submission.sender_session_id,
                    target_sessions,
                    session_routing=submission.session_routing,
                    allow_unavailable=delivery_policy == "inject" and not await_reply,
                )
            message_id = await self.insert_message(
                db,
                sender_id,
                targets,
                submission.content,
                submission.kind,
                idempotency_key,
                None,
                sender_session_id=source_session,
                target_sessions=routes,
                metadata=submission.metadata,
                external_sender=submission.external_sender,
                delivery_policy=delivery_policy,
                await_reply=await_reply,
            )
            accepted = await self._read_message(db, message_id)
            with_turns = delivery_policy == "inject" and await has_turns(db)
            binding = (
                "d.delivery_policy='inject' AND t.turn_id IS NOT NULL "
                "AND t.opener_delivery_id IS NOT d.delivery_id"
                if with_turns
                else "0"
            )
            rows = await db.execute_fetchall(
                "SELECT d.*, r.delivery_id AS result_id, r.result_node_id, "
                "r.delivery_id IS NOT NULL AS result_ready, "
                "CASE WHEN d.state='pending' AND d.turn_id IS NULL THEN ("
                "SELECT COUNT(*) FROM mm_deliveries q WHERE q.recipient_id=d.recipient_id "
                "AND q.target_session_id IS d.target_session_id "
                "AND q.target_branch_id IS d.target_branch_id AND q.seq<=d.seq "
                f"AND {QUEUED_SQL}) ELSE 0 END AS queue_position, "
                f"({binding}) AS policy_applied "
                "FROM mm_deliveries d LEFT JOIN mm_delivery_results r "
                "ON r.delivery_id=d.delivery_id "
                + ("LEFT JOIN turns t ON t.turn_id=d.turn_id " if with_turns else "")
                + "WHERE d.message_id=? ORDER BY d.seq",
                (message_id,),
            )
            snapshots = tuple(
                replace(
                    self.delivery_record(row),
                    display_state=display_state(dict(row)),
                    queue_position=row["queue_position"],
                    policy_applied=bool(row["policy_applied"]),
                )
                for row in rows
            )
            accepted = replace(accepted, deliveries=snapshots)
        return accepted

    async def schedule_task(
        self,
        *,
        agent_id: str,
        run_at: datetime,
        content: str,
        session_id: str | None = None,
        branch_id: str | None = None,
        interval_seconds: int | None = None,
    ) -> ScheduledTask:
        """绑定当前已提交的分支 Head，并持久登记一次性或固定间隔任务。"""
        if run_at.utcoffset() is None:
            raise ValueError("run_at must include a timezone")
        if not content.strip():
            raise ValueError("Scheduled task content is required")
        if interval_seconds is not None and interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")

        async with self.transaction() as db:
            session_id = session_id or await self._default_session(db, agent_id)
            await self._validate_session(db, agent_id, session_id)
            anchor = await (
                await db.execute(
                    "SELECT b.branch_id, b.head_node_id FROM sessions s "
                    "JOIN branches b ON b.session_id=s.session_id "
                    "AND b.branch_id=COALESCE(?, s.active_branch_id) "
                    "WHERE s.session_id=? AND b.lifecycle='open'",
                    (branch_id, session_id),
                )
            ).fetchone()
            if anchor is None:
                raise ValueError("Scheduled task source branch is missing or not open")
            task = ScheduledTask(
                uuid4().hex,
                agent_id,
                session_id,
                anchor["branch_id"],
                anchor["head_node_id"],
                run_at.astimezone(UTC),
                content,
                interval_seconds,
            )
            await db.execute(
                "INSERT INTO mm_scheduled_tasks "
                "(task_id, agent_id, session_id, anchor_branch_id, anchor_node_id, "
                "next_run_at, content, interval_seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task.task_id,
                    task.agent_id,
                    task.session_id,
                    task.anchor_branch_id,
                    task.anchor_node_id,
                    task.run_at.timestamp(),
                    task.content,
                    task.interval_seconds,
                ),
            )
        return task

    async def list_scheduled_runs(self, task_id: str) -> tuple[ScheduledRun, ...]:
        """列出定时任务已投递的执行及可查询的消息和分支 ID。"""
        async with self.lock:
            rows = await (
                await self.require_connection().execute(
                    "SELECT r.*, t.session_id, t.anchor_branch_id, t.anchor_node_id "
                    "FROM mm_scheduled_runs r JOIN mm_scheduled_tasks t USING (task_id) "
                    "WHERE r.task_id=? ORDER BY r.scheduled_at",
                    (task_id,),
                )
            ).fetchall()
        return tuple(self._scheduled_run(row) for row in rows)

    @staticmethod
    def _scheduled_run(row: aiosqlite.Row) -> ScheduledRun:
        return ScheduledRun(
            row["task_id"],
            row["message_id"],
            row["session_id"],
            row["anchor_branch_id"],
            row["anchor_node_id"],
            datetime.fromtimestamp(row["scheduled_at"], UTC),
        )

    async def scheduled_run_for(self, message_id: str) -> ScheduledRun | None:
        """按权威任务运行记录查询原始历史锚点。"""
        async with self.lock:
            row = await (
                await self.require_connection().execute(
                    "SELECT r.*, t.session_id, t.anchor_branch_id, t.anchor_node_id "
                    "FROM mm_scheduled_runs r JOIN mm_scheduled_tasks t USING (task_id) "
                    "WHERE r.message_id=?",
                    (message_id,),
                )
            ).fetchone()
        return self._scheduled_run(row) if row is not None else None

    async def enqueue_due_tasks(self, now: float) -> None:
        """扫描到期任务，在同一事务写入投递、运行与下次触发时间。"""
        async with self.lock:
            rows = await self.require_connection().execute_fetchall(
                "SELECT * FROM mm_scheduled_tasks WHERE next_run_at <= ? "
                "ORDER BY next_run_at, task_id",
                (now,),
            )
        if not rows:
            return
        # 调度器的扫描锁串行推进任务；在写事务内复核源会话可用性。
        async with self.transaction() as db:
            for task in rows:
                task_id = task["task_id"]
                agent_id = task["agent_id"]
                if await self._session_status(db, agent_id, task["session_id"]) != "open":
                    continue
                due = task["next_run_at"]
                occurred_at = datetime.fromtimestamp(due, UTC).isoformat()
                message_id = await self.insert_message(
                    db,
                    f"scheduler:{task_id}",
                    (agent_id,),
                    task["content"],
                    MessageKind.NOTIFICATION,
                    f"scheduled:{occurred_at}",
                    None,
                    target_sessions={agent_id: task["session_id"]},
                    metadata={"scheduled_task_id": task_id, "scheduled_at": occurred_at},
                )
                await db.execute(
                    "INSERT INTO mm_scheduled_runs (message_id, task_id, scheduled_at) "
                    "VALUES (?, ?, ?)",
                    (message_id, task_id, due),
                )
                await db.execute(
                    "UPDATE mm_deliveries SET target_branch_id=? WHERE message_id=?",
                    (message_id, message_id),
                )
                interval = task["interval_seconds"]
                next_run = (
                    None
                    if interval is None
                    else due + (floor((now - due) / interval) + 1) * interval
                )
                await db.execute(
                    "UPDATE mm_scheduled_tasks SET next_run_at=? WHERE task_id=?",
                    (next_run, task_id),
                )

    @staticmethod
    async def _branch_is_open(
        db: aiosqlite.Connection, session_id: str | None, branch_id: str
    ) -> bool:
        row = await (
            await db.execute(
                "SELECT 1 FROM branches WHERE session_id=? AND branch_id=? AND lifecycle='open'",
                (session_id, branch_id),
            )
        ).fetchone()
        return row is not None

    @staticmethod
    async def _scheduled_reply_branch(
        db: aiosqlite.Connection, request: MessageRecord
    ) -> str | None:
        if request.origin_node_id is None or request.sender_session_id is None:
            return None
        row = await (
            await db.execute(
                "WITH RECURSIVE origin_branch(id) AS ("
                "SELECT created_on_branch_id FROM nodes WHERE id=? AND agent_name=? "
                "AND session_id=?), ancestors(id) AS ("
                "SELECT id FROM origin_branch UNION "
                "SELECT b.parent_branch_id FROM branches b JOIN ancestors a ON b.branch_id=a.id "
                "WHERE b.parent_branch_id IS NOT NULL) "
                "SELECT id FROM origin_branch WHERE EXISTS ("
                "SELECT 1 FROM ancestors JOIN mm_scheduled_runs r ON r.message_id=ancestors.id)",
                (request.origin_node_id, request.sender_id, request.sender_session_id),
            )
        ).fetchone()
        return row[0] if row is not None else None

    async def _backfill_scheduled_reply_routes(self, db: aiosqlite.Connection) -> None:
        """为旧库中尚未消费的回复恢复任务分支路由。"""
        rows = await (
            await db.execute(
                "SELECT d.delivery_id, response.reply_to FROM mm_deliveries d "
                "JOIN mm_messages response ON response.message_id=d.message_id "
                "WHERE response.kind='response' AND d.state!='completed' "
                "AND d.consumed_node_id IS NULL AND d.target_session_id IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM mm_scheduled_runs)"
            )
        ).fetchall()
        for row in rows:
            request = await self._read_message(db, row["reply_to"])
            branch_id = await self._scheduled_reply_branch(db, request)
            if branch_id is not None:
                await db.execute(
                    "UPDATE mm_deliveries SET target_branch_id=? WHERE delivery_id=?",
                    (branch_id, row["delivery_id"]),
                )

    async def _default_session(self, db: aiosqlite.Connection, agent_id: str) -> str:
        exists = await (
            await db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chain_meta'")
        ).fetchone()
        row = (
            await (
                await db.execute(
                    "SELECT active_session_id FROM chain_meta WHERE agent_name=?", (agent_id,)
                )
            ).fetchone()
            if exists
            else None
        )
        if row is None:
            raise ValueError(f"Persisted default session required for agent: {agent_id}")
        return str(row[0])

    async def _resolve_sessions(
        self,
        db: aiosqlite.Connection,
        sender: str,
        targets: tuple[str, ...],
        key: str,
        sender_session: str | None,
        target_sessions: Mapping[str, str] | None,
        *,
        session_routing: bool,
        allow_unavailable: bool = False,
    ) -> tuple[str | None, dict[str, str], str | None]:
        supplied = dict(target_sessions or {})
        if set(supplied) - set(targets):
            raise ValueError("target_sessions contains a non-recipient")
        existing = await (
            await db.execute(
                "SELECT message_id, sender_session_id FROM mm_messages "
                "WHERE sender_id=? AND idempotency_key=?",
                (sender, key),
            )
        ).fetchone()
        if existing is not None:
            rows = await (
                await db.execute(
                    "SELECT recipient_id, target_session_id FROM mm_deliveries WHERE message_id=?",
                    (existing[0],),
                )
            ).fetchall()
            frozen = {row[0]: row[1] for row in rows if row[1] is not None}
            if sender_session is not None and sender_session != existing[1]:
                raise ValueError("Idempotency key conflicts with sender session")
            if any(frozen.get(target) != session for target, session in supplied.items()):
                raise ValueError("Idempotency key conflicts with target session")
            return existing[1], frozen, existing[0]
        if not session_routing and sender_session is None and target_sessions is None:
            return None, {}, None
        source = sender_session or await self._default_session(db, sender)
        await self._validate_session(db, sender, source)
        routes = {}
        for target in targets:
            session = supplied.get(target) or await self._default_session(db, target)
            await self._validate_session(db, target, session, allow_unavailable=allow_unavailable)
            routes[target] = session
        return source, routes, None

    @staticmethod
    def delivery_record(row: aiosqlite.Row) -> DeliveryRecord:
        return DeliveryRecord(
            row["delivery_id"],
            row["message_id"],
            row["recipient_id"],
            DeliveryState.BLOCKED if row["blocked_reason"] else DeliveryState(row["state"]),
            row["attempts"],
            row["error"],
            row["consumed_node_id"],
            row["consumed_session_id"],
            row["result_id"] is not None,
            row["result_node_id"],
            row["target_session_id"],
            row["blocked_reason"],
            row["last_node_id"],
            bool(row["resume_requested"]),
            row["turn_id"],
            row["delivery_policy"],
            bool(row["parked"]),
            row["parked_reason"],
            row["queue_block_reason"] if "queue_block_reason" in row.keys() else None,
            target_branch_id=row["target_branch_id"],
        )

    async def insert_message(
        self,
        db: aiosqlite.Connection,
        sender: str,
        recipients: tuple[str, ...],
        content: str,
        kind: MessageKind,
        key: str,
        reply_to: str | None,
        message_id: str | None = None,
        origin_node_id: str | None = None,
        sender_session_id: str | None = None,
        target_sessions: Mapping[str, str] | None = None,
        metadata: Mapping[str, object] | None = None,
        external_sender: bool = False,
        delivery_policy: Literal["inject", "queue"] = "queue",
        await_reply: bool = True,
        target_branch_id: str | None = None,
    ) -> str:
        routes = dict(target_sessions or {})
        stored_metadata = dict(metadata or {})
        # 候选轮次是受理时的约束，不属于持久消息或发送方的幂等参数。
        allowed_turn_ids = stored_metadata.pop("allowed_injection_turn_ids", None)
        if allowed_turn_ids is not None and (
            not isinstance(allowed_turn_ids, list)
            or not all(isinstance(turn_id, str) for turn_id in allowed_turn_ids)
        ):
            raise ValueError("allowed_injection_turn_ids must be a list of strings")
        allowed_turns_json = json.dumps(allowed_turn_ids) if allowed_turn_ids is not None else None
        parts = [list(recipients), content, kind.value, reply_to]
        if sender_session_id is not None or routes:
            parts.extend([sender_session_id, sorted(routes.items())])
        if stored_metadata or external_sender:
            parts.extend([stored_metadata, external_sender])
        if target_branch_id is not None:
            parts.append({"target_branch_id": target_branch_id})
        if delivery_policy != "queue" or not await_reply:
            parts.append({"delivery_policy": delivery_policy, "await_reply": await_reply})
        payload = json.dumps(parts, ensure_ascii=False)
        row = await (
            await db.execute(
                "SELECT message_id, payload FROM mm_messages "
                "WHERE sender_id=? AND idempotency_key=?",
                (sender, key),
            )
        ).fetchone()
        if row is not None:
            if row["payload"] != payload:
                raise ValueError("Idempotency key conflicts with an existing payload")
            if origin_node_id is not None:
                await db.execute(
                    "UPDATE mm_messages SET origin_node_id=? "
                    "WHERE message_id=? AND origin_node_id IS NULL",
                    (origin_node_id, row["message_id"]),
                )
            return str(row["message_id"])
        message_id = message_id or self._message_id(sender, key)
        await db.execute(
            "INSERT INTO mm_messages "
            "(message_id, sender_id, content, kind, reply_to, "
            "idempotency_key, payload, accepted_at, origin_node_id, sender_session_id, "
            "metadata, external_sender) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                message_id,
                sender,
                content,
                kind.value,
                reply_to,
                key,
                payload,
                time.time(),
                origin_node_id,
                sender_session_id,
                json.dumps(stored_metadata, ensure_ascii=False),
                int(external_sender),
            ),
        )
        inject_with_turns = delivery_policy == "inject" and await has_turns(db)
        for target in recipients:
            session = routes.get(target)
            policy = delivery_policy
            if inject_with_turns and session is not None:
                pausing = await (
                    await db.execute(
                        "SELECT 1 FROM turns t JOIN mm_deliveries opener "
                        "ON opener.delivery_id=t.opener_delivery_id "
                        "WHERE t.agent_name=? AND t.session_id=? "
                        "AND t.status IN ('open','waiting_hitl') "
                        "AND opener.target_branch_id IS ? "
                        "AND json_extract(t.metadata, '$.pause.mode') IS NOT NULL",
                        (target, session, target_branch_id),
                    )
                ).fetchone()
                if pausing:
                    policy = "queue"
            blocked = None
            if session is not None and await self._session_status(db, target, session) != "open":
                blocked = "target_session_unavailable"
            elif target_branch_id is not None and not await self._branch_is_open(
                db, session, target_branch_id
            ):
                blocked = "target_branch_unavailable"
            delivery_id = uuid4().hex
            await db.execute(
                "INSERT INTO mm_deliveries "
                "(delivery_id, message_id, recipient_id, state, target_session_id, blocked_reason, "
                "delivery_policy, target_branch_id) VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)",
                (
                    delivery_id,
                    message_id,
                    target,
                    session,
                    blocked,
                    policy,
                    target_branch_id,
                ),
            )
            if (
                policy == "inject"
                and not await_reply
                and kind == MessageKind.REQUEST
                and reply_to is None
                and (metadata or {}).get("message_type")
                not in ("tool_result", "result", "error", "broadcast")
                and not (metadata or {}).get("inline_reply")
                and not (metadata or {}).get("return_reply")
                and not (metadata or {}).get("execute_ability")
                and blocked is None
                and session is not None
                and inject_with_turns
            ):
                await db.execute(
                    "UPDATE mm_deliveries SET turn_id=(SELECT turn_id FROM turns "
                    "WHERE agent_name=? AND session_id=? AND status IN ('open','waiting_hitl') "
                    "AND json_extract(metadata, '$.pause.mode') IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM mm_deliveries opener "
                    "WHERE opener.delivery_id=turns.opener_delivery_id "
                    "AND opener.target_branch_id IS NOT NULL) "
                    "AND (? IS NULL OR EXISTS ("
                    " SELECT 1 FROM json_each(?) WHERE value=turns.turn_id))) "
                    "WHERE delivery_id=? AND state='pending' AND turn_id IS NULL "
                    "AND consumed_node_id IS NULL AND blocked_reason IS NULL AND parked=0",
                    (target, session, allowed_turns_json, allowed_turns_json, delivery_id),
                )
        if (metadata or {}).get("room_projection"):
            await db.execute(
                "INSERT OR IGNORE INTO mm_room_projections(message_id) VALUES (?)", (message_id,)
            )
        return message_id

    async def _has_turn_schema(self, db: aiosqlite.Connection) -> bool:
        """判断链库是否已完成轮次与审批迁移。"""
        rows = await (
            await db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('turns', 'hitl_requests')"
            )
        ).fetchall()
        return len(rows) == 2

    async def dispatch_turn_schema(self, db: aiosqlite.Connection, *, require_turns: bool) -> bool:
        if not require_turns:
            return await has_turns(db)
        if not await self._has_turn_schema(db):
            raise RuntimeError("Durable turn schema is required for atomic delivery")
        return True

    @staticmethod
    def _next_delivery_sql(with_turns: bool = True) -> str:
        reason = blocker_reason_sql(with_turns)
        pause = (
            "(SELECT json_extract(t.metadata, '$.pause') FROM turns t "
            "WHERE t.turn_id=d.turn_id AND t.opener_delivery_id=d.delivery_id "
            "AND t.status IN ('open','waiting_hitl') "
            "AND json_extract(t.metadata, '$.pause.resume')=1)"
            if with_turns
            else "NULL"
        )
        return (
            "WITH queue_heads AS (SELECT MIN(d.seq) AS seq FROM mm_deliveries d "
            "WHERE d.recipient_id=? "
            "AND d.state='pending' AND ((d.turn_id IS NULL AND d.consumed_node_id IS NULL) "
            f"OR (d.resume_requested=1 AND d.consumed_node_id IS NOT NULL) OR {pause} IS NOT NULL) "
            "AND d.blocked_reason IS NULL AND d.parked=0 "
            "GROUP BY d.target_session_id, d.target_branch_id) "
            f"SELECT d.*, {pause} AS pause_metadata "
            "FROM queue_heads h JOIN mm_deliveries d ON d.seq=h.seq "
            "WHERE NOT EXISTS (SELECT 1 FROM mm_messages reply JOIN mm_inline_waits w "
            "ON w.message_id=reply.reply_to WHERE reply.message_id=d.message_id "
            "AND w.state='waiting') AND NOT EXISTS (SELECT 1 FROM mm_deliveries prior "
            + blocker_joins(with_turns)
            + "WHERE prior.recipient_id=d.recipient_id AND prior.seq<d.seq "
            "AND prior.target_session_id IS d.target_session_id "
            "AND prior.target_branch_id IS d.target_branch_id AND prior.parked=0 "
            f"AND ({reason}) IS NOT NULL) ORDER BY d.seq LIMIT 1"
        )

    @staticmethod
    def _checkpoint_inline_requests(checkpoint: aiosqlite.Row) -> list[str]:
        if not json.loads(checkpoint["metadata"] or "{}").get("pending_tool_replies"):
            return []
        results = deserialize_action_results(json.loads(checkpoint["action_results"])) or []
        return list(
            {
                pending["message_id"]
                for entry in results
                if (result := entry["action_result"]) is not None
                and (pending := result.data.get("await_reply")) is not None
            }
        )

    async def _resume_checkpoint(
        self, db: aiosqlite.Connection, delivery: aiosqlite.Row
    ) -> tuple[aiosqlite.Row | None, str | None]:
        if delivery["consumed_node_id"] is None:
            return None, "input_not_consumed"
        if delivery["last_node_id"] is None:
            return None, "last_checkpoint_unknown"
        node = await (
            await db.execute(
                "SELECT n.*, b.head_node_id, b.lifecycle AS branch_lifecycle, "
                "s.lifecycle AS session_lifecycle, s.active_branch_id "
                "FROM nodes n JOIN branches b ON b.branch_id=n.created_on_branch_id "
                "AND b.session_id=n.session_id JOIN sessions s ON s.session_id=n.session_id "
                "WHERE n.id=?",
                (delivery["last_node_id"],),
            )
        ).fetchone()
        if node is None or (node["agent_name"], node["session_id"]) != (
            delivery["recipient_id"],
            delivery["consumed_session_id"],
        ):
            return node, "checkpoint_missing_or_foreign"
        if node["session_lifecycle"] != "open" or node["branch_lifecycle"] != "open":
            return node, "session_or_branch_closed"
        if (
            node["head_node_id"] != node["id"]
            or (delivery["target_branch_id"] or node["active_branch_id"])
            != node["created_on_branch_id"]
        ):
            return node, "session_head_changed"
        if request_ids := self._checkpoint_inline_requests(node):
            async with db.execute(
                "SELECT COUNT(*) FROM mm_inline_waits w WHERE w.parent_delivery_id=? "
                "AND w.message_id IN (SELECT value FROM json_each(?)) "
                "AND w.state IN ('waiting','released') AND NOT EXISTS ("
                "SELECT 1 FROM mm_messages m JOIN mm_deliveries d ON d.message_id=m.message_id "
                "WHERE m.reply_to=w.message_id AND d.recipient_id=? AND ("
                "d.state!='pending' OR d.turn_id IS NOT NULL OR d.consumed_node_id IS NOT NULL "
                "OR EXISTS (SELECT 1 FROM mm_delivery_results r "
                "WHERE r.delivery_id=d.delivery_id)))",
                (delivery["delivery_id"], json.dumps(request_ids), delivery["recipient_id"]),
            ) as cursor:
                available = await cursor.fetchone()
            assert available is not None
            if available[0] != len(request_ids):
                return node, "inline_reply_unavailable"
        return node, None

    async def _read_message(self, db: aiosqlite.Connection, message_id: str) -> MessageRecord:
        row = await (
            await db.execute("SELECT * FROM mm_messages WHERE message_id=?", (message_id,))
        ).fetchone()
        if row is None:
            raise KeyError(message_id)
        recipients = await (
            await db.execute(
                "SELECT recipient_id FROM mm_deliveries WHERE message_id=? ORDER BY recipient_id",
                (message_id,),
            )
        ).fetchall()
        return MessageRecord(
            message_id,
            row["sender_id"],
            tuple(item[0] for item in recipients),
            row["content"],
            MessageKind(row["kind"]),
            row["reply_to"],
            row["accepted_at"],
            row["origin_node_id"],
            row["sender_session_id"],
            json.loads(row["metadata"]),
            bool(row["external_sender"]),
        )

    async def _session_status(
        self, db: aiosqlite.Connection, agent_id: str, session_id: str
    ) -> str | None:
        exists = await (
            await db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'")
        ).fetchone()
        if exists is None:
            return None
        row = await (
            await db.execute(
                "SELECT lifecycle FROM sessions WHERE agent_name=? AND session_id=?",
                (agent_id, session_id),
            )
        ).fetchone()
        return row[0] if row else None

    async def _validate_session(
        self,
        db: aiosqlite.Connection,
        agent_id: str,
        session_id: str | None,
        *,
        allow_unavailable: bool = False,
    ) -> None:
        status = await self._session_status(db, agent_id, session_id) if session_id else None
        if status is None or (status != "open" and not allow_unavailable):
            raise ValueError(f"Session is missing, not open or owned by another agent: {agent_id}")
