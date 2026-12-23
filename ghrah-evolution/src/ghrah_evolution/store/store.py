# ruff: noqa: E501
"""独立 SQLite 中的运行、证据、候选和幂等命令；不在事务里等待外部服务。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..domain.models import EvolutionError, canonical_bytes, sha256_digest, utc_timestamp
from ..domain.policies import get_policy
from .schema import SCHEMA_SQL, SCHEMA_VERSION


class RunCancelledError(Exception):
    """Worker 在阶段边界观察到取消标记。"""


def _now(clock: Callable[[], datetime]) -> str:
    return utc_timestamp(clock())


def _loads(value: str | None) -> Any:
    return None if value is None else json.loads(value)


def _dumps(value: Any) -> str:
    return canonical_bytes(value).decode("utf-8")


class EvolutionStore:
    """一个独立数据库文件的短事务存储；调用者负责在事务外执行网络调用。"""

    def __init__(self, path: str | Path, *, clock: Callable[[], datetime] | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock or (lambda: datetime.now(UTC))
        with self._connect() as connection:
            connection.executescript(SCHEMA_SQL)
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES (?,?)",
                (SCHEMA_VERSION, _now(self.clock)),
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=3.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=3000")
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """显式立即写事务；异常自动回滚。"""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            else:
                connection.execute("COMMIT")

    def _event(
        self, connection: sqlite3.Connection, run_id: str, event_type: str, payload: Any, now: str
    ) -> None:
        seq = connection.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM run_events WHERE run_id=?", (run_id,)
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO run_events(run_id,seq,type,payload_json,created_at) VALUES (?,?,?,?,?)",
            (run_id, seq, event_type, None if payload is None else _dumps(payload), now),
        )

    def _command_result(
        self,
        connection: sqlite3.Connection,
        scope: str,
        key: str,
        digest: str,
    ) -> dict[str, Any] | None:
        row = connection.execute(
            "SELECT request_digest,response_json FROM command_idempotency WHERE scope=? AND idempotency_key=?",
            (scope, key),
        ).fetchone()
        if row is None:
            return None
        if row["request_digest"] != digest:
            raise EvolutionError("IDEMPOTENCY_CONFLICT", "同一幂等键不能用于不同请求")
        return _loads(row["response_json"])

    def _remember(
        self,
        connection: sqlite3.Connection,
        scope: str,
        key: str,
        digest: str,
        response: dict[str, Any],
        now: str,
    ) -> None:
        connection.execute(
            "INSERT INTO command_idempotency(scope,idempotency_key,request_digest,response_json,created_at) VALUES (?,?,?,?,?)",
            (scope, key, digest, _dumps(response), now),
        )

    def submit_run(
        self,
        *,
        run_id: str,
        source: dict[str, Any],
        target: dict[str, Any],
        policy_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """幂等入队一次固定源/目标的运行；同键异载荷拒绝。"""
        policy = get_policy(policy_id)
        if policy is None:
            raise EvolutionError("POLICY_NOT_FOUND", "只能选择内置的自进化策略")
        request = {
            "source": source,
            "target": target,
            "policy_id": policy.policy_id,
            "policy_version": policy.version,
            "policy_digest": policy.policy_digest,
        }
        digest = sha256_digest(request)
        now = _now(self.clock)
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM runs WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if existing is not None:
                if existing["request_digest"] != digest:
                    raise EvolutionError("IDEMPOTENCY_CONFLICT", "同一幂等键不能用于不同的运行请求")
                return self._run_view(connection, existing)
            connection.execute(
                """INSERT INTO runs(id,idempotency_key,request_digest,source_json,target_json,
                policy_id,policy_version,policy_digest,status,stage,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?, 'queued','queued',?,?)""",
                (
                    run_id,
                    idempotency_key,
                    digest,
                    _dumps(source),
                    _dumps(target),
                    policy.policy_id,
                    policy.version,
                    policy.policy_digest,
                    now,
                    now,
                ),
            )
            self._event(connection, run_id, "queued", None, now)
            return self._run_view(
                connection,
                connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone(),
            )

    def _run_view(self, connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        candidates = connection.execute(
            "SELECT id,ordinal,generator,stage_state,invalid_reason,revision,created_at,updated_at FROM candidates WHERE run_id=? ORDER BY ordinal",
            (row["id"],),
        ).fetchall()
        return {
            "id": row["id"],
            "status": row["status"],
            "stage": row["stage"],
            "source": _loads(row["source_json"]),
            "target": _loads(row["target_json"]),
            "policy_id": row["policy_id"],
            "policy_version": row["policy_version"],
            "policy_digest": row["policy_digest"],
            "cancel_requested": bool(row["cancel_requested"]),
            "error": _loads(row["error_json"]),
            "evidence_digest": row["evidence_digest"],
            "revision": row["revision"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
            "candidates": [dict(item) for item in candidates],
        }

    def get_run(self, run_id: str) -> dict[str, Any]:
        """读取运行摘要与候选索引。"""
        from .queries import get_run

        return get_run(self, run_id)

    def list_runs(self, **filters: Any) -> dict[str, Any]:
        """按过滤器分页读取运行摘要。"""
        from .queries import list_runs

        return list_runs(self, **filters)

    def cancel_run(
        self, *, run_id: str, expected_revision: int, idempotency_key: str
    ) -> dict[str, Any]:
        """按修订 CAS 取消；queued 立即终止，执行中只设置协作式取消标记。"""
        request = {"run_id": run_id, "expected_revision": expected_revision}
        digest = sha256_digest(request)
        now = _now(self.clock)
        scope = f"run_cancel:{run_id}"
        with self.transaction() as connection:
            previous = self._command_result(connection, scope, idempotency_key, digest)
            if previous is not None:
                return previous
            row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise EvolutionError("RUN_NOT_FOUND", "运行不存在")
            if row["revision"] != expected_revision:
                if row["status"] in ("completed", "failed", "cancelled"):
                    raise EvolutionError("ALREADY_TERMINAL", "运行已经结束，不能使用新的幂等键取消")
                raise EvolutionError(
                    "REVISION_CONFLICT",
                    "运行版本已变化，请刷新后重试",
                    details={"revision": row["revision"]},
                )
            if row["status"] in ("completed", "failed", "cancelled"):
                raise EvolutionError("ALREADY_TERMINAL", "运行已经结束")
            if row["status"] == "queued":
                connection.execute(
                    "UPDATE runs SET status='cancelled',cancel_requested=1,revision=revision+1,updated_at=?,finished_at=? WHERE id=?",
                    (now, now, run_id),
                )
            else:
                connection.execute(
                    "UPDATE runs SET cancel_requested=1,stage='cancelling',revision=revision+1,updated_at=? WHERE id=?",
                    (now, run_id),
                )
            self._event(
                connection,
                run_id,
                "cancel_requested",
                {"expected_revision": expected_revision},
                now,
            )
            view = self._run_view(
                connection,
                connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone(),
            )
            self._remember(connection, scope, idempotency_key, digest, view, now)
            return view

    def claim_run(self, *, run_id: str | None = None) -> dict[str, Any] | None:
        """Worker 以 CAS 领取最早的 queued 运行并转入证据阶段。"""
        now = _now(self.clock)
        with self.transaction() as connection:
            if run_id is None:
                row = connection.execute(
                    "SELECT * FROM runs WHERE status='queued' ORDER BY created_at,id LIMIT 1"
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT * FROM runs WHERE id=? AND status='queued'", (run_id,)
                ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE runs SET status='running',stage='evidence',started_at=?,updated_at=?,revision=revision+1 WHERE id=? AND status='queued' AND cancel_requested=0",
                (now, now, row["id"]),
            )
            self._event(connection, row["id"], "claimed", None, now)
            return self._run_view(
                connection,
                connection.execute("SELECT * FROM runs WHERE id=?", (row["id"],)).fetchone(),
            )

    def save_evidence(
        self,
        run_id: str,
        *,
        items: list[dict[str, Any]],
        redactions: dict[str, int],
        omitted_count: int,
        next_stage: str = "extracting",
    ) -> dict[str, Any]:
        """保存已脱敏固定证据快照并推进阶段；取消的运行不再写后续产物。"""
        now = _now(self.clock)
        digest = sha256_digest(items)
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise EvolutionError("RUN_NOT_FOUND", "运行不存在")
            if row["cancel_requested"] or row["status"] == "cancelled":
                raise RunCancelledError(run_id)
            if row["status"] != "running":
                raise EvolutionError("RUN_NOT_ACTIVE", "只有执行中的运行可以写证据")
            if connection.execute(
                "SELECT 1 FROM evidence_snapshots WHERE run_id=?", (run_id,)
            ).fetchone():
                raise EvolutionError("RUN_NOT_ACTIVE", "该运行的证据快照已写入")
            raw_bytes = sum(len(_dumps(item).encode("utf-8")) for item in items)
            connection.execute(
                "INSERT INTO evidence_snapshots(run_id,status,source_json,digest,item_count,redactions_json,omitted_count,raw_bytes,created_at,completed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    "complete",
                    row["source_json"],
                    digest,
                    len(items),
                    _dumps(redactions),
                    omitted_count,
                    raw_bytes,
                    now,
                    now,
                ),
            )
            for item in items:
                seq = item["seq"]
                connection.execute(
                    "INSERT INTO evidence_items(run_id,seq,kind,turn_id,payload_json) VALUES (?,?,?,?,?)",
                    (
                        run_id,
                        seq,
                        str(item.get("kind", "unknown")),
                        str(item.get("turn_id", "")),
                        _dumps(item),
                    ),
                )
            connection.execute(
                "UPDATE runs SET evidence_digest=?,stage=?,revision=revision+1,updated_at=? WHERE id=?",
                (digest, next_stage, now, run_id),
            )
            self._event(
                connection,
                run_id,
                "evidence_complete",
                {"digest": digest, "count": len(items)},
                now,
            )
            return self._run_view(
                connection,
                connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone(),
            )

    def finish_run(
        self, run_id: str, *, status: str, stage: str, error: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """以 CAS 写运行终态；completed 仅代表主流程完成，不代表已发布。"""
        if status not in ("completed", "failed", "cancelled"):
            raise ValueError("终态只能是 completed/failed/cancelled")
        now = _now(self.clock)
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise EvolutionError("RUN_NOT_FOUND", "运行不存在")
            if row["status"] in ("completed", "failed", "cancelled"):
                return self._run_view(connection, row)
            connection.execute(
                "UPDATE runs SET status=?,stage=?,error_json=?,cancel_requested=?,revision=revision+1,updated_at=?,finished_at=? WHERE id=?",
                (
                    status,
                    stage,
                    None if error is None else _dumps(error),
                    1 if status == "cancelled" else row["cancel_requested"],
                    now,
                    now,
                    run_id,
                ),
            )
            self._event(connection, run_id, status, error, now)
            return self._run_view(
                connection,
                connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone(),
            )
