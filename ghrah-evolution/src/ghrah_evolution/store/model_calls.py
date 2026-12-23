"""模型调用意图与回执的短事务持久化；外部调用一律发生在事务之外。"""

from __future__ import annotations

from typing import Any

from ..domain.models import EvolutionError, sha256_digest
from .operations import dumps, get_conn_run, loads, now_text
from .store import EvolutionStore, RunCancelledError


def read_model_call(store: EvolutionStore, run_id: str) -> dict[str, Any] | None:
    """读取本运行的模型调用检查点；不存在返回 None。"""
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM model_invocations WHERE run_id=?", (run_id,)).fetchone()
    return dict(row) if row is not None else None


def create_model_call(
    store: EvolutionStore, run_id: str, *, client_request_key: str, request: dict[str, Any]
) -> dict[str, Any]:
    """在任何网络提交前原子持久化模型意图；同键同请求可恢复，异请求拒绝。"""
    digest = sha256_digest(request)
    now = now_text(store)
    with store.transaction() as conn:
        run = get_conn_run(conn, run_id)
        if run["cancel_requested"] or run["status"] == "cancelled":
            raise RunCancelledError(run_id)
        if run["status"] != "running" or run["stage"] != "proposing":
            raise EvolutionError("RUN_NOT_ACTIVE", "运行不在 proposing 阶段")
        existing = conn.execute(
            "SELECT * FROM model_invocations WHERE run_id=?", (run_id,)
        ).fetchone()
        if existing is not None:
            if (
                existing["client_request_key"] != client_request_key
                or existing["request_digest"] != digest
            ):
                raise EvolutionError("MODEL_REQUEST_CONFLICT", "同一运行的模型调用意图不可更改")
            return dict(existing)
        conn.execute(
            "INSERT INTO model_invocations(run_id,client_request_key,request_digest,"
            "request_json,status,attempts,created_at,updated_at) "
            "VALUES (?,?,?,?,'pending',0,?,?)",
            (run_id, client_request_key, digest, dumps(request), now, now),
        )
        store._event(
            conn,
            run_id,
            "model_requested",
            {"client_request_key": client_request_key, "request_digest": digest},
            now,
        )
    row = read_model_call(store, run_id)
    assert row is not None
    return row


def mark_model_submitted(
    store: EvolutionStore, run_id: str, invocation_id: str, *, status: str
) -> None:
    """CAS 记录网关受理的调用 ID；尚未受理的意图保持 pending 以便同键续查。"""
    now = now_text(store)
    with store.transaction() as conn:
        row = conn.execute("SELECT * FROM model_invocations WHERE run_id=?", (run_id,)).fetchone()
        if row is None or row["status"] != "pending":
            return
        conn.execute(
            "UPDATE model_invocations SET invocation_id=?,status='submitted',"
            "attempts=attempts+1,updated_at=? WHERE run_id=? AND status='pending'",
            (invocation_id, now, run_id),
        )
        conn.execute(
            "UPDATE runs SET model_call_id=?,updated_at=?,revision=revision+1 WHERE id=?",
            (invocation_id, now, run_id),
        )
        store._event(
            conn,
            run_id,
            "model_submitted",
            {"invocation_id": invocation_id, "status": status},
            now,
        )


def record_model_poll(
    store: EvolutionStore, run_id: str, *, next_poll_at: float, attempts: int
) -> None:
    """保存下次可查询时间与轮询计数；模型仍处于未知在途状态。"""
    now = now_text(store)
    with store.transaction() as conn:
        row = conn.execute("SELECT * FROM model_invocations WHERE run_id=?", (run_id,)).fetchone()
        if row is None or row["status"] != "submitted":
            return
        conn.execute(
            "UPDATE model_invocations SET attempts=?,next_poll_at=?,updated_at=? "
            "WHERE run_id=? AND status='submitted'",
            (attempts, str(next_poll_at), now, run_id),
        )


def finish_model_call(
    store: EvolutionStore,
    run_id: str,
    *,
    status: str,
    output: Any = None,
    usage: Any = None,
    error: Any = None,
    invocation_id: str | None = None,
) -> None:
    """写入显式终态事实；只允许从 pending/submitted 前进，迟到回执不能覆盖终态。"""
    if status not in ("succeeded", "failed", "cancelled"):
        raise ValueError("非法模型调用终态")
    now = now_text(store)
    with store.transaction() as conn:
        row = conn.execute("SELECT * FROM model_invocations WHERE run_id=?", (run_id,)).fetchone()
        if row is None or row["status"] not in ("pending", "submitted"):
            return
        conn.execute(
            "UPDATE model_invocations SET status=?,invocation_id=COALESCE(invocation_id,?),"
            "output_json=?,usage_json=?,error_json=?,next_poll_at=NULL,updated_at=?,"
            "finished_at=? WHERE run_id=?",
            (
                status,
                invocation_id,
                dumps(output) if output is not None else None,
                dumps(usage) if usage is not None else None,
                dumps(error) if error is not None else None,
                now,
                now,
                run_id,
            ),
        )
        if invocation_id is not None:
            conn.execute(
                "UPDATE runs SET model_call_id=?,updated_at=?,revision=revision+1 WHERE id=?",
                (invocation_id, now, run_id),
            )
        store._event(
            conn,
            run_id,
            "model_finished",
            {"status": status, "error": error if isinstance(error, dict) else None},
            now,
        )


def model_request(store: EvolutionStore, run_id: str) -> dict[str, Any]:
    """读取本运行模型意图请求，仅用于同一幂等键提交或恢复。"""
    row = read_model_call(store, run_id)
    if row is None:
        raise EvolutionError("MODEL_REQUEST_NOT_FOUND", "模型调用意图不存在")
    value = loads(row["request_json"])
    if not isinstance(value, dict):
        raise EvolutionError("MODEL_REQUEST_INVALID", "持久化的模型请求不是对象")
    return value
