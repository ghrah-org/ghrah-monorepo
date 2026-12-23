# ruff: noqa: E501
"""服务与 Worker 共用的短事务持久化；本模块不执行任何网络或模型调用。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..domain.models import EvolutionError, canonical_bytes, sha256_digest, utc_timestamp
from .store import EvolutionStore, RunCancelledError

_CANDIDATE_WORK_STATES = ("draft", "staging")


def dumps(value: Any) -> str:
    """把 JSON 值编码为规范 UTF-8 文本。"""
    return canonical_bytes(value).decode("utf-8")


def loads(value: str | None) -> Any:
    """解码可空 JSON 列。"""
    return None if value is None else json.loads(value)


def now_text(store: EvolutionStore) -> str:
    """返回当前服务时钟的 UTC RFC3339 文本。"""
    return utc_timestamp(store.clock())


def run_row(store: EvolutionStore, run_id: str) -> dict[str, Any]:
    """读取原始运行行；不存在时抛出 RUN_NOT_FOUND。"""
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise EvolutionError("RUN_NOT_FOUND", "运行不存在")
    return dict(row)


def candidate_row(store: EvolutionStore, candidate_id: str) -> dict[str, Any]:
    """读取原始候选行；不存在时抛出 CANDIDATE_NOT_FOUND。"""
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM candidates WHERE id=?", (candidate_id,)).fetchone()
    if row is None:
        raise EvolutionError("CANDIDATE_NOT_FOUND", "候选不存在")
    return dict(row)


def get_conn_run(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """在指定连接上读取运行行。"""
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise EvolutionError("RUN_NOT_FOUND", "运行不存在")
    return dict(row)


def get_conn_candidate(conn: sqlite3.Connection, candidate_id: str) -> dict[str, Any]:
    """在指定连接上读取候选行。"""
    row = conn.execute("SELECT * FROM candidates WHERE id=?", (candidate_id,)).fetchone()
    if row is None:
        raise EvolutionError("CANDIDATE_NOT_FOUND", "候选不存在")
    return dict(row)


def is_cancelled(store: EvolutionStore, run_id: str) -> bool:
    """判断运行是否已收到取消标记或已取消。"""
    row = run_row(store, run_id)
    return bool(row["cancel_requested"]) or row["status"] == "cancelled"


def evidence_items_for(store: EvolutionStore, run_id: str) -> list[dict[str, Any]]:
    """按 seq 升序读取已脱敏固定证据。"""
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT payload_json FROM evidence_items WHERE run_id=? ORDER BY seq", (run_id,)
        ).fetchall()
    return [json.loads(row["payload_json"]) for row in rows]


def snapshot_for(store: EvolutionStore, run_id: str) -> dict[str, Any] | None:
    """读取证据快照元数据。"""
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM evidence_snapshots WHERE run_id=?", (run_id,)).fetchone()
    return None if row is None else dict(row)


def unit_rows(store: EvolutionStore, run_id: str) -> list[dict[str, Any]]:
    """读取运行抽出的经验单元。"""
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM experience_units WHERE run_id=? ORDER BY ordinal", (run_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def candidate_rows(store: EvolutionStore, run_id: str) -> list[dict[str, Any]]:
    """按 ordinal 读取运行的全部候选。"""
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM candidates WHERE run_id=? ORDER BY ordinal", (run_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def set_run_stage(store: EvolutionStore, run_id: str, stage: str) -> bool:
    """在运行仍活动且未取消时推进阶段；取消时抛出 RunCancelledError。"""
    now = now_text(store)
    with store.transaction() as conn:
        row = get_conn_run(conn, run_id)
        if row["cancel_requested"] or row["status"] == "cancelled":
            raise RunCancelledError(run_id)
        if row["status"] != "running":
            raise EvolutionError("RUN_NOT_ACTIVE", "只有执行中的运行可以推进阶段")
        conn.execute(
            "UPDATE runs SET stage=?,revision=revision+1,updated_at=? WHERE id=?",
            (stage, now, run_id),
        )
        return True


def record_candidate_invalid(
    store: EvolutionStore, candidate_id: str, *, code: str, message: str
) -> None:
    """把候选标为 invalid 并保存拒绝原因与原始草稿。"""
    now = now_text(store)
    with store.transaction() as conn:
        conn.execute(
            "UPDATE candidates SET stage_state='invalid',invalid_reason=?,stage_error_json=?,revision=revision+1,updated_at=? WHERE id=? AND stage_state='draft'",
            (
                code,
                dumps({"code": code, "message": message, "retryable": False}),
                now,
                candidate_id,
            ),
        )


def record_candidate_materialized(
    store: EvolutionStore, candidate_id: str, *, diff: dict[str, Any], patched_sha256: str
) -> None:
    """保存可物化草稿的 diff 与补丁摘要，内容仍保持 draft。"""
    now = now_text(store)
    with store.transaction() as conn:
        conn.execute(
            "UPDATE candidates SET diff_json=?,patched_sha256=?,updated_at=? WHERE id=? AND stage_state='draft' AND invalid_reason IS NULL",
            (dumps(diff), patched_sha256, now, candidate_id),
        )


def mark_staging(store: EvolutionStore, candidate_id: str) -> bool:
    """CAS draft→staging；只有成功者可以调用 Core 暂存。"""
    now = now_text(store)
    with store.transaction() as conn:
        cursor = conn.execute(
            "UPDATE candidates SET stage_state='staging',updated_at=? WHERE id=? AND stage_state='draft' AND invalid_reason IS NULL",
            (now, candidate_id),
        )
        return cursor.rowcount == 1


def mark_staged(
    store: EvolutionStore,
    candidate_id: str,
    *,
    core_candidate_id: str,
    core_candidate_digest: str,
    changed_paths: list[str],
) -> bool:
    """CAS staging→staged 并保存 Core 返回的不可变身份。"""
    now = now_text(store)
    with store.transaction() as conn:
        cursor = conn.execute(
            "UPDATE candidates SET stage_state='staged',core_candidate_id=?,core_candidate_digest=?,core_changed_paths_json=?,stage_error_json=NULL,revision=revision+1,updated_at=? WHERE id=? AND stage_state='staging'",
            (core_candidate_id, core_candidate_digest, dumps(changed_paths), now, candidate_id),
        )
        return cursor.rowcount == 1


def mark_stage_failed(store: EvolutionStore, candidate_id: str, *, error: dict[str, Any]) -> bool:
    """CAS staging→stage_failed 并记录稳定错误。"""
    now = now_text(store)
    with store.transaction() as conn:
        cursor = conn.execute(
            "UPDATE candidates SET stage_state='stage_failed',stage_error_json=?,revision=revision+1,updated_at=? WHERE id=? AND stage_state IN ('draft','staging')",
            (dumps(error), now, candidate_id),
        )
        return cursor.rowcount == 1


def insert_assessment(
    store: EvolutionStore,
    *,
    assessment_id: str,
    candidate_id: str,
    seq: int,
    submit_key: str,
    connection: sqlite3.Connection | None = None,
) -> None:
    """追加一条 submitting 评估；可在调用方事务连接内执行。"""
    now = now_text(store)

    def _run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO assessments(id,candidate_id,seq,submit_key,status,created_at,updated_at) VALUES (?,?,?,?,'submitting',?,?)",
            (assessment_id, candidate_id, seq, submit_key, now, now),
        )
        run_id = conn.execute(
            "SELECT run_id FROM candidates WHERE id=?", (candidate_id,)
        ).fetchone()[0]
        store._event(
            conn,
            run_id,
            "assessment_submitting",
            {"candidate_id": candidate_id, "assessment_id": assessment_id},
            now,
        )

    if connection is not None:
        _run(connection)
    else:
        with store.transaction() as conn:
            _run(conn)


def update_assessment(
    store: EvolutionStore,
    assessment_id: str,
    *,
    status: str | None = None,
    inspection_id: str | None = None,
    report: dict[str, Any] | None = None,
    finished: bool = False,
    error_code: str | None = None,
    error_message: str | None = None,
) -> bool:
    """更新评估状态、报告与时间戳，保留轮询请求的幂等性。"""
    now = now_text(store)
    with store.transaction() as conn:
        row = conn.execute("SELECT * FROM assessments WHERE id=?", (assessment_id,)).fetchone()
        if row is None:
            return False
        if status is None:
            conn.execute(
                "UPDATE assessments SET inspection_id=COALESCE(?,inspection_id),updated_at=? WHERE id=?",
                (inspection_id, now, assessment_id),
            )
            return True
        sets = ["status=?", "updated_at=?"]
        params: list[Any] = [status, now]
        if inspection_id is not None:
            sets.append("inspection_id=?")
            params.append(inspection_id)
        if error_code is not None:
            sets.append("error_code=?")
            params.append(error_code)
        if error_message is not None:
            sets.append("error_message=?")
            params.append(error_message)
        if report is not None:
            policy = report.get("policy") if isinstance(report.get("policy"), dict) else {}
            report_digest = report.get("report_digest")
            sets.extend(
                [
                    "report_json=?",
                    "report_digest=?",
                    "report_id=?",
                    "policy_id=?",
                    "policy_version=?",
                    "policy_digest=?",
                    "report_created_at=?",
                    "expires_at=?",
                ]
            )
            params.extend(
                [
                    dumps(report),
                    report_digest if isinstance(report_digest, str) else None,
                    report.get("report_id")
                    or inspection_id
                    or row["inspection_id"]
                    or row["report_id"],
                    policy.get("id"),
                    policy.get("version"),
                    policy.get("policy_digest"),
                    report.get("created_at"),
                    report.get("expires_at"),
                ]
            )
        if finished:
            sets.append("finished_at=?")
            params.append(now)
        params.append(assessment_id)
        conn.execute(f"UPDATE assessments SET {', '.join(sets)} WHERE id=?", params)
        candidate_id = row["candidate_id"]
        run_id = conn.execute(
            "SELECT run_id FROM candidates WHERE id=?", (candidate_id,)
        ).fetchone()[0]
        store._event(
            conn,
            run_id,
            "assessment_updated",
            {"candidate_id": candidate_id, "assessment_id": assessment_id, "status": status},
            now,
        )
        return True


def new_submit_key(candidate_id: str, assessment_id: str) -> str:
    """由候选与评估标识派生稳定的质检提交键。"""
    return sha256_digest({"candidate_id": candidate_id, "assessment_id": assessment_id})
