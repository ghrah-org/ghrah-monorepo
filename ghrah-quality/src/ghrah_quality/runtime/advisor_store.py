"""顾问作业的持久化方法；与检查仓储共享同一 SQLite 连接与事务边界。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from ..domain.report import utc_timestamp


class AdvisorJobStore:
    """承载 advisor_jobs 的幂等写入、调用编号保存、轮询与终态 CAS。"""

    def ensure_advisor_job(
        self,
        *,
        inspection_id: str,
        submit_key: str,
        request_digest: str,
        request_json: str,
        now: datetime,
    ) -> dict[str, object]:
        """在已经持久化检查后写入唯一顾问作业；重启不更换提交键或请求。"""
        stamp = utc_timestamp(now)
        with self._write() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO advisor_jobs (
                  inspection_id, submit_key, request_digest, request_json,
                  invocation_id, status, output_json, usage_json, error_code,
                  attempts, next_poll_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, NULL, 'pending_submit', NULL, NULL, NULL,
                          0, ?, ?, ?)""",
                (inspection_id, submit_key, request_digest, request_json, stamp, stamp, stamp),
            )
            row = connection.execute(
                "SELECT * FROM advisor_jobs WHERE inspection_id = ?", (inspection_id,)
            ).fetchone()
            assert row is not None
            return dict(row)

    def get_advisor_job(self, inspection_id: str) -> dict[str, object] | None:
        """读取顾问作业原始行，不存在返回 None。"""
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM advisor_jobs WHERE inspection_id = ?", (inspection_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def next_advisor_inspection(self, now: datetime) -> dict[str, object] | None:
        """返回到期且仍在顾问阶段的检查；取消请求不受轮询时间限制。"""
        stamp = utc_timestamp(now)
        with self._read() as connection:
            row = connection.execute(
                """SELECT i.* FROM inspections i JOIN advisor_jobs j ON j.inspection_id = i.id
                   WHERE i.status = 'running' AND i.stage = 'advisor'
                     AND (i.cancel_requested = 1 OR j.next_poll_at IS NULL OR j.next_poll_at <= ?)
                   ORDER BY i.updated_at ASC, i.id ASC LIMIT 1""",
                (stamp,),
            ).fetchone()
            return dict(row) if row is not None else None

    def save_advisor_invocation(
        self,
        inspection_id: str,
        invocation_id: str,
        *,
        now: datetime,
        next_poll_at: datetime,
        from_submit: bool,
    ) -> bool:
        """保存网关受理编号；只有作业仍未终态时允许更新。"""
        stamp = utc_timestamp(now)
        poll = utc_timestamp(next_poll_at)
        with self._write() as connection:
            if from_submit:
                changed = connection.execute(
                    """UPDATE advisor_jobs
                       SET invocation_id = ?, status = 'submitted', attempts = attempts + 1,
                           next_poll_at = ?, updated_at = ?
                       WHERE inspection_id = ? AND status IN ('pending_submit', 'submitted')""",
                    (invocation_id, poll, stamp, inspection_id),
                )
            else:
                changed = connection.execute(
                    """UPDATE advisor_jobs
                       SET attempts = attempts + 1, next_poll_at = ?, updated_at = ?
                       WHERE inspection_id = ? AND status = 'submitted' AND invocation_id = ?""",
                    (poll, stamp, inspection_id, invocation_id),
                )
            return changed.rowcount == 1

    def schedule_advisor_poll(
        self, inspection_id: str, *, now: datetime, next_poll_at: datetime
    ) -> bool:
        """记录可恢复轮询的下次时间；不改变作业状态或调用编号。"""
        with self._write() as connection:
            changed = connection.execute(
                """UPDATE advisor_jobs SET next_poll_at = ?, updated_at = ?
                   WHERE inspection_id = ? AND status IN ('pending_submit', 'submitted')""",
                (utc_timestamp(next_poll_at), utc_timestamp(now), inspection_id),
            )
            return changed.rowcount == 1

    def finish_advisor_job(
        self,
        inspection_id: str,
        *,
        status: str,
        now: datetime,
        output_json: str | None = None,
        usage_json: str | None = None,
        error_code: str | None = None,
    ) -> bool:
        """把未终态作业 CAS 为 succeeded/failed/cancelled，保留首次终态。"""
        if status not in {"succeeded", "failed", "cancelled"}:
            raise ValueError("invalid terminal advisor status")
        with self._write() as connection:
            changed = connection.execute(
                """UPDATE advisor_jobs
                   SET status = ?, output_json = COALESCE(?, output_json),
                       usage_json = COALESCE(?, usage_json), error_code = ?,
                       next_poll_at = NULL, updated_at = ?
                   WHERE inspection_id = ?
                     AND status IN ('pending_submit', 'submitted')""",
                (
                    status,
                    output_json,
                    usage_json,
                    error_code,
                    utc_timestamp(now),
                    inspection_id,
                ),
            )
            return changed.rowcount == 1


def decode_json_column(value: Any) -> Any:
    """解析历史 JSON 列；空值仍返回 None，损坏内容由领域层拒绝。"""
    if value is None:
        return None
    return json.loads(str(value))
