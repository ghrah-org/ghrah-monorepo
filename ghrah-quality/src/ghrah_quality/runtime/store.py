"""SQLite 仓储：短事务、幂等写、分页与终态 CAS。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from ..contracts import TERMINAL_STATUSES, QualityError
from ..domain.models import SubjectRef, canonical_bytes
from ..domain.report import utc_timestamp
from .advisor_store import AdvisorJobStore
from .schema import DDL, MIGRATION_VERSION, SCHEMA_VERSION


class QualityStore(AdvisorJobStore):
    """单实例 SQLite 仓储；每个方法独立连接，写入用 BEGIN IMMEDIATE。"""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=3.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=3000")
        return connection

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            connection.execute("ROLLBACK")
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise QualityError("BUSY", "质检数据库暂忙，请稍后重试") from exc
            raise
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        """在首次启动时创建数据库、WAL 和 v1 表。"""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA_VERSION + ";\n".join(DDL) + ";")
            existing = connection.execute("SELECT version FROM schema_migrations").fetchall()
            if existing and [row["version"] for row in existing] != [MIGRATION_VERSION]:
                raise RuntimeError("不支持的质检数据库迁移版本")
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)",
                (MIGRATION_VERSION,),
            )
        finally:
            connection.close()

    @staticmethod
    def _event(
        connection: sqlite3.Connection, inspection_id: str, kind: str, now: str, payload=None
    ) -> None:
        row = connection.execute(
            "SELECT COALESCE(MAX(seq), 0) AS seq FROM inspection_events WHERE inspection_id = ?",
            (inspection_id,),
        ).fetchone()
        seq = int(row["seq"]) + 1
        if seq <= 64:
            encoded = json.dumps(payload, ensure_ascii=False) if payload is not None else None
            connection.execute(
                "INSERT INTO inspection_events VALUES (?, ?, ?, ?, ?)",
                (inspection_id, seq, kind, encoded, now),
            )

    def submit(
        self,
        *,
        inspection_id: str,
        idempotency_key: str,
        request_digest: str,
        subject: SubjectRef,
        policy_id: str,
        policy_version: int,
        policy_digest: str,
        rules_digest: str,
        now: datetime,
    ) -> tuple[dict[str, object], bool]:
        """原子写入 queued 检查；相同幂等键和请求只创建一次。"""
        stamp = utc_timestamp(now)
        with self._write() as connection:
            existing = connection.execute(
                "SELECT * FROM inspections WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing is not None:
                if existing["request_digest"] != request_digest:
                    raise QualityError("IDEMPOTENCY_CONFLICT", "幂等键已用于不同请求")
                return dict(existing), False
            connection.execute(
                """INSERT INTO inspections (
                  id, idempotency_key, request_digest, subject_kind, subject_id, subject_digest,
                  policy_id, policy_version, policy_digest, rules_digest, status, stage,
                  verdict, cancel_requested, error_json, revision, created_at, updated_at,
                  started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 'queued',
                          NULL, 0, NULL, 1, ?, ?, NULL, NULL)""",
                (
                    inspection_id,
                    idempotency_key,
                    request_digest,
                    subject.kind,
                    subject.id,
                    subject.digest,
                    policy_id,
                    policy_version,
                    policy_digest,
                    rules_digest,
                    stamp,
                    stamp,
                ),
            )
            self._event(connection, inspection_id, "queued", stamp)
            row = connection.execute(
                "SELECT * FROM inspections WHERE id = ?", (inspection_id,)
            ).fetchone()
            return dict(row), True

    def get_inspection(self, inspection_id: str) -> dict[str, object] | None:
        """读取一次检查，不存在返回 None。"""
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM inspections WHERE id = ?", (inspection_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def get_report(self, inspection_id: str) -> dict[str, object] | None:
        """读取不可变报告行。"""
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM reports WHERE inspection_id = ?", (inspection_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def list_inspections(
        self,
        *,
        limit: int,
        cursor: tuple[str, str] | None,
        status: str | None,
        verdict: str | None,
        policy_id: str | None,
        subject_id: str | None,
    ) -> list[dict[str, object]]:
        """按创建时间与 ID 倒序读取 limit+1 行。"""
        clauses: list[str] = []
        params: list[object] = []
        for column, value in (
            ("status", status),
            ("verdict", verdict),
            ("policy_id", policy_id),
            ("subject_id", subject_id),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if cursor is not None:
            clauses.append("(created_at < ? OR (created_at = ? AND id < ?))")
            params.extend((cursor[0], cursor[0], cursor[1]))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit + 1)
        with self._read() as connection:
            rows = connection.execute(
                f"SELECT * FROM inspections{where} ORDER BY created_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
            return [dict(row) for row in rows]

    def claim_next(self, now: datetime) -> dict[str, object] | None:
        """由唯一 worker 原子领取最旧的排队检查。"""
        stamp = utc_timestamp(now)
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM inspections WHERE status = 'queued' "
                "ORDER BY created_at ASC, id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            inspection_id = row["id"]
            updated = connection.execute(
                """UPDATE inspections
                   SET status = 'running', stage = 'fetching', started_at = ?,
                       updated_at = ?, revision = revision + 1
                   WHERE id = ? AND status = 'queued'""",
                (stamp, stamp, inspection_id),
            )
            if updated.rowcount != 1:
                return None
            self._event(connection, inspection_id, "claimed", stamp)
            current = connection.execute(
                "SELECT * FROM inspections WHERE id = ?", (inspection_id,)
            ).fetchone()
            return dict(current)

    def set_stage(
        self,
        inspection_id: str,
        expected_revision: int,
        from_stage: str,
        to_stage: str,
        now: datetime,
    ) -> int | None:
        """推进未取消的运行阶段并返回新修订号。"""
        stamp = utc_timestamp(now)
        with self._write() as connection:
            updated = connection.execute(
                """UPDATE inspections SET stage = ?, updated_at = ?, revision = revision + 1
                   WHERE id = ? AND status = 'running' AND stage = ? AND cancel_requested = 0
                     AND revision = ?""",
                (to_stage, stamp, inspection_id, from_stage, expected_revision),
            )
            if updated.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT revision FROM inspections WHERE id = ?", (inspection_id,)
            ).fetchone()
            return int(row["revision"])

    def finalize_with_report(
        self,
        *,
        inspection_id: str,
        expected_revision: int,
        report_id: str,
        report: dict[str, object],
        report_json: str,
        now: datetime,
    ) -> bool:
        """仅当未请求取消时，同一事务写入报告并进入 succeeded。"""
        stamp = utc_timestamp(now)
        with self._write() as connection:
            updated = connection.execute(
                """UPDATE inspections
                   SET status = 'succeeded', stage = 'finalizing', verdict = ?,
                       updated_at = ?, finished_at = ?, revision = revision + 1
                   WHERE id = ? AND status = 'running' AND cancel_requested = 0
                     AND revision = ?""",
                (
                    report["verdict"],
                    stamp,
                    stamp,
                    inspection_id,
                    expected_revision,
                ),
            )
            if updated.rowcount != 1:
                return False
            connection.execute(
                "INSERT INTO reports VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    report_id,
                    inspection_id,
                    report["verdict"],
                    report["report_digest"],
                    report_json,
                    report["created_at"],
                    report["expires_at"],
                ),
            )
            self._event(connection, inspection_id, "deterministic_completed", stamp)
            self._event(connection, inspection_id, "report_created", stamp)
            return True

    def _finish_running(
        self,
        inspection_id: str,
        expected_revision: int,
        now: datetime,
        *,
        status: str,
        error: dict[str, object] | None = None,
        require_cancel: bool = False,
    ) -> bool:
        stamp = utc_timestamp(now)
        error_json = json.dumps(error, ensure_ascii=False, separators=(",", ":")) if error else None
        cancellation_clause = " AND cancel_requested = 0" if status == "failed" else ""
        if require_cancel:
            cancellation_clause = " AND cancel_requested = 1"
        with self._write() as connection:
            updated = connection.execute(
                f"""UPDATE inspections
                    SET status = ?, error_json = ?, updated_at = ?, finished_at = ?,
                        revision = revision + 1
                    WHERE id = ? AND status = 'running' AND revision = ?{cancellation_clause}""",
                (
                    status,
                    error_json,
                    stamp,
                    stamp,
                    inspection_id,
                    expected_revision,
                ),
            )
            if updated.rowcount != 1:
                return False
            self._event(
                connection, inspection_id, "cancelled" if status == "cancelled" else "failed", stamp
            )
            return True

    def mark_failed(
        self, inspection_id: str, expected_revision: int, error: dict[str, object], now: datetime
    ) -> bool:
        """将运行中的检查标记为失败，保留最后阶段。"""
        return self._finish_running(
            inspection_id, expected_revision, now, status="failed", error=error
        )

    def mark_cancelled(self, inspection_id: str, expected_revision: int, now: datetime) -> bool:
        """兑现已请求的运行中取消；没有取消意图时拒绝。"""
        return self._finish_running(
            inspection_id, expected_revision, now, status="cancelled", require_cancel=True
        )

    def cancel(
        self,
        *,
        inspection_id: str,
        expected_revision: int,
        idempotency_key: str,
        request_digest: str,
        now: datetime,
    ) -> tuple[dict[str, object], bool]:
        """幂等记录取消意图；queued 直接取消，running 等待 worker CAS。"""
        stamp = utc_timestamp(now)
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM inspections WHERE id = ?", (inspection_id,)
            ).fetchone()
            if row is None:
                raise QualityError("NOT_FOUND", "检查不存在")
            previous = connection.execute(
                "SELECT * FROM cancel_requests WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if previous is not None:
                if previous["request_digest"] != request_digest:
                    raise QualityError("IDEMPOTENCY_CONFLICT", "幂等键已用于不同请求")
                current = connection.execute(
                    "SELECT * FROM inspections WHERE id = ?", (inspection_id,)
                ).fetchone()
                return dict(current), False
            if row["status"] in TERMINAL_STATUSES:
                raise QualityError(
                    "ALREADY_TERMINAL", "检查已经结束，不能取消", details={"status": row["status"]}
                )
            if row["revision"] != expected_revision:
                raise QualityError("REVISION_CONFLICT", "检查版本已经变化，请刷新后重试")
            connection.execute(
                "INSERT INTO cancel_requests VALUES (?, ?, ?, ?)",
                (idempotency_key, inspection_id, request_digest, stamp),
            )
            if row["status"] == "queued":
                connection.execute(
                    """UPDATE inspections
                       SET status = 'cancelled', cancel_requested = 1, updated_at = ?,
                           finished_at = ?, revision = revision + 1
                       WHERE id = ? AND status = 'queued' AND revision = ?""",
                    (stamp, stamp, inspection_id, expected_revision),
                )
                self._event(connection, inspection_id, "cancelled", stamp)
            else:
                connection.execute(
                    """UPDATE inspections
                       SET cancel_requested = 1, updated_at = ?, revision = revision + 1
                       WHERE id = ? AND status = 'running' AND revision = ?""",
                    (stamp, inspection_id, expected_revision),
                )
            current = connection.execute(
                "SELECT * FROM inspections WHERE id = ?", (inspection_id,)
            ).fetchone()
            return dict(current), True


def encode_report(report: dict[str, object]) -> str:
    """以规范化 JSON 字节保存报告。"""
    return canonical_bytes(report).decode("utf-8")
