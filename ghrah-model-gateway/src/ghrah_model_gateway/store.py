"""模型网关调用的 SQLite 权威记录与幂等状态迁移。"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .models import ModelInvocation

_TERMINAL = ("succeeded", "failed", "cancelled")


class GatewayStore:
    """保存提交键、请求摘要、调用终态与迟到结果屏障。"""

    def __init__(self, path: str | Path):
        """建立自有连接；生产路径由发行装配提供，不默认写入家目录。"""
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row

    def initialize(self) -> None:
        """创建幂等 schema，并启用 WAL 与忙等待。"""
        with self._lock, self._connection:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA busy_timeout=5000")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS model_invocations (
                    id TEXT PRIMARY KEY,
                    client_request_key TEXT NOT NULL UNIQUE,
                    purpose TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN
                        ('queued','running','succeeded','failed','cancelled')),
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    output_text TEXT,
                    model TEXT,
                    usage_json TEXT,
                    error_code TEXT,
                    error_message TEXT,
                    retryable INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def close(self) -> None:
        """关闭自有连接。"""
        with self._lock:
            self._connection.close()

    @staticmethod
    def _view(row: sqlite3.Row) -> ModelInvocation:
        usage = json.loads(row["usage_json"]) if row["usage_json"] is not None else {}
        return ModelInvocation(
            invocation_id=str(row["id"]),
            client_request_key=str(row["client_request_key"]),
            status=str(row["status"]),
            purpose=str(row["purpose"]),
            output_text=row["output_text"],
            model=row["model"],
            usage=usage,
            error_code=row["error_code"],
            error_message=row["error_message"],
            retryable=bool(row["retryable"]),
            attempts=int(row["attempts"]),
            cancel_requested=bool(row["cancel_requested"]),
        )

    def get(self, invocation_id: str) -> ModelInvocation | None:
        """按平台调用标识读取视图。"""
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM model_invocations WHERE id=?", (invocation_id,)
            ).fetchone()
        return None if row is None else self._view(row)

    def lookup(self, client_request_key: str) -> ModelInvocation | None:
        """按提交键读取已受理调用，用于提交应答丢失后的查回。"""
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM model_invocations WHERE client_request_key=?",
                (client_request_key,),
            ).fetchone()
        return None if row is None else self._view(row)

    def request_record(self, invocation_id: str) -> tuple[dict[str, object], str] | None:
        """返回持久化的规范请求及其摘要，仅供网关执行器读取。"""
        with self._lock:
            row = self._connection.execute(
                "SELECT request_json,request_digest FROM model_invocations WHERE id=?",
                (invocation_id,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["request_json"]), str(row["request_digest"])

    def insert(
        self,
        *,
        invocation_id: str,
        client_request_key: str,
        purpose: str,
        request_json: str,
        request_digest: str,
        now: datetime,
    ) -> tuple[ModelInvocation, bool]:
        """原子插入新调用；相同提交键直接返回原记录而不覆盖。"""
        stamp = now.isoformat()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._connection.execute(
                    "SELECT * FROM model_invocations WHERE client_request_key=?",
                    (client_request_key,),
                ).fetchone()
                if existing is not None:
                    self._connection.commit()
                    return self._view(existing), False
                self._connection.execute(
                    """
                    INSERT INTO model_invocations(
                        id,client_request_key,purpose,request_json,request_digest,status,
                        created_at,updated_at
                    ) VALUES (?,?,?,?,?,'queued',?,?)
                    """,
                    (
                        invocation_id,
                        client_request_key,
                        purpose,
                        request_json,
                        request_digest,
                        stamp,
                        stamp,
                    ),
                )
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        created = self.get(invocation_id)
        assert created is not None
        return created, True

    def claim_next(self, now: datetime) -> ModelInvocation | None:
        """领取最早排队的调用并标记运行中；一次尝试先持久化。"""
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT * FROM model_invocations WHERE status='queued' "
                    "ORDER BY created_at,id LIMIT 1"
                ).fetchone()
                if row is None:
                    self._connection.commit()
                    return None
                self._connection.execute(
                    "UPDATE model_invocations SET status='running',attempts=attempts+1,"
                    "updated_at=? WHERE id=? AND status='queued'",
                    (now.isoformat(), row["id"]),
                )
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        return self.get(str(row["id"]))

    def request_cancel(self, invocation_id: str, now: datetime) -> bool:
        """取消尚未运行的调用，或为在途调用设置迟到结果屏障。"""
        with self._lock:
            row = self.get(invocation_id)
            if row is None or row.status in _TERMINAL:
                return False
            status = "cancelled" if row.status == "queued" else row.status
            self._connection.execute(
                "UPDATE model_invocations SET status=?,cancel_requested=1,updated_at=? WHERE id=?",
                (status, now.isoformat(), invocation_id),
            )
            self._connection.commit()
        return True

    def finish(
        self,
        invocation_id: str,
        *,
        status: str,
        now: datetime,
        output_text: str | None = None,
        model: str | None = None,
        usage: dict[str, object] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        retryable: bool = False,
    ) -> bool:
        """仅允许运行中的调用写入一次终态；已请求取消时丢弃迟到输出。"""
        if status not in _TERMINAL:
            raise ValueError("finish 只接受终态")
        with self._lock:
            row = self.get(invocation_id)
            if row is None or row.status != "running":
                return False
            if row.cancel_requested:
                status = "cancelled"
                output_text = model = None
                usage = None
                error_code = error_message = None
                retryable = False
            self._connection.execute(
                """
                UPDATE model_invocations SET status=?,output_text=?,model=?,usage_json=?,
                    error_code=?,error_message=?,retryable=?,updated_at=?
                WHERE id=? AND status='running'
                """,
                (
                    status,
                    output_text if status == "succeeded" else None,
                    model,
                    json.dumps(usage, ensure_ascii=False) if usage is not None else None,
                    error_code if status == "failed" else None,
                    error_message if status == "failed" else None,
                    int(bool(retryable)) if status == "failed" else 0,
                    now.isoformat(),
                    invocation_id,
                ),
            )
            self._connection.commit()
        return True

    def recover_orphans(self, now: datetime) -> int:
        """启动时把无法继续的在途尝试记为可重试失败，不盲目重发产生费用。"""
        message = "网关重启时调用仍在途，结果未知；不自动重试"
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE model_invocations SET status='failed',error_code='UNKNOWN',"
                "error_message=?,retryable=1,updated_at=? WHERE status='running'",
                (message, now.isoformat()),
            )
            self._connection.commit()
            return int(cursor.rowcount)
