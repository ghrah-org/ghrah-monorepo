# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""任务存储：``<root>/quality.db`` 里的 ``quality_checks`` 表就是唯一权威。

和「文件即任务」的旧实现相比，这里多出来的是**容灾**：进程崩溃后任务行还在，
调度方按心跳判断它是否已经没人管，从而重新认领并执行。为此有三条硬约束：

1. **单写者、行级 CAS**：认领用 ``UPDATE ... WHERE state=? AND attempts=?``，
   ``rowcount`` 为 1 才算抢到，多个进程同时恢复也不会重复执行；
2. **心跳即租约**：运行中的任务定期刷 ``heartbeat_at``；只有心跳过旧的 ``running``
   / ``queued`` 才会被重新认领，不靠 ``os.kill`` 猜进程死活（Windows 上那样做
   会真的杀进程）；
3. **报告双写**：数据库是权威，磁盘上的 ``<check_id>/report.yaml`` 只是可重建的
   导出物（给人看、给下游读文件），导出失败不影响任务结论。

``synchronous=FULL`` 是刻意选的重于性能：这里每次检查只写十来行，宁愿慢一点，
也不要进程/机器掉电后丢已提交的终态。读写、恢复、报告等职责拆在同目录的
``store_schema`` / ``store_tasks`` / ``store_reports`` / ``store_recovery`` 里，
本模块保留 :class:`CheckStore` 的连接、读取、列表与内部行映射，公开入口不变。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ghrah.subject.quality.errors import (
    QualityNotFoundError,
    QualityUnavailableError,
)
from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import (
    CheckReport,
    CheckState,
    CheckStatus,
    CheckSummary,
    CheckTask,
    Page,
    Verdict,
)
from ghrah.subject.quality.store_recovery import _RecoveryStoreMixin
from ghrah.subject.quality.store_reports import _ReportStoreMixin
from ghrah.subject.quality.store_schema import (
    _CHECK_ID_PATTERN,
    DB_FILE,
    REPORT_EXPORT,
    TRAJECTORY_FILE,
    RecoveredTask,
    _loads,
    _migrate,
    host_name,
)
from ghrah.subject.quality.store_tasks import _TaskStoreMixin

__all__ = [
    "DB_FILE",
    "REPORT_EXPORT",
    "TRAJECTORY_FILE",
    "CheckStore",
    "RecoveredTask",
    "host_name",
]


class CheckStore(_TaskStoreMixin, _ReportStoreMixin, _RecoveryStoreMixin):
    """一个检查根下的任务库。

    Args:
        root: 任务存储根（绝对路径；库文件为 ``<root>/quality.db``）
        max_attempts: 同一任务最多被尝试几次（含首次）
    """

    def __init__(self, root: Path, *, max_attempts: int = 2) -> None:
        self._root = Path(root)
        self._max_attempts = max(1, max_attempts)
        self._conn: sqlite3.Connection | None = None

    @property
    def root(self) -> Path:
        """任务存储根目录。"""

        return self._root

    @property
    def db_path(self) -> Path:
        """任务库路径。"""

        return self._root / DB_FILE

    def close(self) -> None:
        """关闭连接（幂等）。"""

        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:  # pragma: no cover - 关闭失败无可挽回
                pass
            self._conn = None

    # ── 连接与建表 ──

    def _db(self) -> sqlite3.Connection:
        """惰性打开连接并确保 schema 存在。"""

        if self._conn is not None:
            return self._conn
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.db_path, timeout=5.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA busy_timeout=5000")
            _migrate(connection)
        except (OSError, sqlite3.Error) as exc:
            raise QualityUnavailableError(f"任务库不可用: {self.db_path} ({exc})") from exc
        self._conn = connection
        return connection

    def _require_id(self, check_id: str) -> str:
        """校验 ``check_id`` 形状。"""

        if not _CHECK_ID_PATTERN.fullmatch(check_id):
            raise QualityNotFoundError(f"非法的 check_id: {check_id!r}")
        return check_id

    # ── 读取 ──

    def exists(self, check_id: str) -> bool:
        """任务行是否存在。"""

        row = self._row(check_id)
        return row is not None

    def read_status(self, check_id: str) -> CheckStatus:
        """读取运行态。

        Raises:
            QualityNotFoundError: 任务不存在
        """

        row = self._require_row(check_id)
        return self._status_of(row)

    def read_task(self, check_id: str) -> CheckTask:
        """读取冻结的输入快照。

        Raises:
            QualityNotFoundError: 任务不存在或快照损坏
        """

        row = self._require_row(check_id)
        return self._task_of(row)

    def read_facts(self, check_id: str) -> PackageFacts:
        """读取取证快照（恢复执行时用）。

        Raises:
            QualityNotFoundError: 任务不存在或快照缺失
        """

        row = self._require_row(check_id)
        payload = _loads(row["facts_json"])
        if not payload:
            raise QualityNotFoundError(f"任务缺少取证快照: {check_id}")
        try:
            return PackageFacts.model_validate(payload)
        except Exception as exc:  # noqa: BLE001 - pydantic 异常统一归为损坏
            raise QualityNotFoundError(f"取证快照损坏: {check_id} ({exc})") from exc

    def read_report(self, check_id: str) -> CheckReport | None:
        """读取报告；未产出返回 None。"""

        row = self._require_row(check_id)
        payload = _loads(row["report_json"])
        if not payload:
            return None
        return CheckReport.model_validate(payload)

    # ── 列表 ──

    def list_summaries(
        self,
        *,
        limit: int = 50,
        cursor: str | None = None,
        project_id: str | None = None,
    ) -> Page[CheckSummary]:
        """按创建时间倒序列出任务（游标分页）。

        Args:
            limit: 本页条数（1–500）
            cursor: 上一页的 ``next_cursor``
            project_id: 只看该 Project 的任务；``None`` 表示不按 Project 过滤

        Returns:
            摘要分页
        """

        if limit < 1:
            raise QualityUnavailableError("limit 必须 ≥ 1")
        limit = min(limit, 500)
        connection = self._db()
        params: list[Any] = []
        conditions: list[str] = []
        if project_id is not None:
            conditions.append("project_id = ?")
            params.append(project_id)
        if cursor:
            created_at, check_id = _decode_cursor(cursor)
            conditions.append("(created_at < ? OR (created_at = ? AND check_id > ?))")
            params.extend([created_at, created_at, check_id])
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        params.append(limit + 1)
        try:
            rows = connection.execute(
                "SELECT * FROM quality_checks" + where + " ORDER BY created_at DESC, check_id ASC"
                " LIMIT ?",
                params,
            ).fetchall()
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"读取任务列表失败: {exc}") from exc
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        items = [self._summary_of(row) for row in page_rows]
        next_cursor = (
            _encode_cursor(items[-1].created_at, items[-1].check_id) if has_more and items else None
        )
        return Page[CheckSummary](items=items, next_cursor=next_cursor, has_more=has_more)

    # ── 内部 ──

    def _export_dir(self, check_id: str) -> Path:
        return self._root / check_id

    def _row(self, check_id: str) -> sqlite3.Row | None:
        self._require_id(check_id)
        try:
            rows = (
                self._db()
                .execute("SELECT * FROM quality_checks WHERE check_id=?", (check_id,))
                .fetchall()
            )
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"读取任务失败: {exc}") from exc
        return rows[0] if rows else None

    def _require_row(self, check_id: str) -> sqlite3.Row:
        row = self._row(check_id)
        if row is None:
            raise QualityNotFoundError(f"任务不存在: {check_id}")
        return row

    def _status_of(self, row: sqlite3.Row) -> CheckStatus:
        try:
            return CheckStatus.model_validate(
                {
                    "check_id": row["check_id"],
                    "state": row["state"],
                    "created_at": row["created_at"],
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "owner_pid": row["owner_pid"],
                    "owner_host": row["owner_host"],
                    "heartbeat_at": row["heartbeat_at"],
                    "attempts": row["attempts"],
                    "progress": _loads(row["progress_json"]),
                    "engine": _loads(row["engine_json"]),
                    "error": _loads(row["error_json"]) or None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            raise QualityNotFoundError(f"任务状态损坏: {row['check_id']} ({exc})") from exc

    def _task_of(self, row: sqlite3.Row) -> CheckTask:
        try:
            return CheckTask.model_validate(_loads(row["task_json"]))
        except Exception as exc:  # noqa: BLE001
            raise QualityNotFoundError(f"任务快照损坏: {row['check_id']} ({exc})") from exc

    def _summary_of(self, row: sqlite3.Row) -> CheckSummary:
        state = CheckState.INVALID
        error = ""
        try:
            state = CheckState(row["state"])
        except ValueError:
            error = f"未知状态: {row['state']}"
        try:
            error_payload = _loads(row["error_json"])
        except TypeError, ValueError:
            error_payload = {}
        detail = error_payload.get("detail")
        if isinstance(detail, str) and detail:
            error = detail
        verdict: Verdict | None = None
        try:
            report_payload = _loads(row["report_json"])
            if report_payload:
                verdict = Verdict(report_payload.get("verdict", ""))
        except ValueError, TypeError:
            verdict = None
        return CheckSummary(
            check_id=row["check_id"],
            state=state,
            package=row["package"],
            ability=row["ability"],
            target_skill=row["target_skill"],
            project_id=row["project_id"],
            verdict=verdict,
            created_at=row["created_at"],
            finished_at=row["finished_at"],
            error=error,
            owner_pid=row["owner_pid"],
            started_at=row["started_at"],
            heartbeat_at=row["heartbeat_at"],
            attempts=int(row["attempts"] or 0),
        )


def _encode_cursor(created_at: str, check_id: str) -> str:
    """列表游标：``(created_at, check_id)`` 的位置编码。"""

    import base64

    raw = json.dumps([created_at, check_id], ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[str, str]:
    """解析列表游标。"""

    import base64

    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
    except (ValueError, TypeError, UnicodeDecodeError) as exc:
        raise QualityUnavailableError("非法游标") from exc
    if (
        not isinstance(payload, list)
        or len(payload) != 2
        or not all(isinstance(part, str) for part in payload)
    ):
        raise QualityUnavailableError("非法游标")
    return payload[0], payload[1]
