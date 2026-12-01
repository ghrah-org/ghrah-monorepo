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
也不要进程/机器掉电后丢已提交的终态。
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import sqlite3
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from ghrah.quality.errors import (
    QualityNotFoundError,
    QualityNotReadyError,
    QualityUnavailableError,
)
from ghrah.quality.facts import PackageFacts
from ghrah.quality.models import (
    CheckReport,
    CheckState,
    CheckStatus,
    CheckSummary,
    CheckTask,
    Page,
    Verdict,
    utc_now,
)

__all__ = [
    "DB_FILE",
    "REPORT_EXPORT",
    "TRAJECTORY_FILE",
    "CheckStore",
    "RecoveredTask",
]

logger = logging.getLogger(__name__)

DB_FILE = "quality.db"
"""任务库文件名（相对 root）。"""

REPORT_EXPORT = "report.yaml"
TRAJECTORY_FILE = "trajectory.jsonl"

_SCHEMA_VERSION = 3
"""schema 版本；2 起记录 ``owner_host``（同机才能用 pid 判死），3 起记录 ``project_id``。"""
_CHECK_ID_PATTERN = re.compile(r"^[0-9a-f]{8,64}$")
"""``check_id`` 只允许小写十六进制：它进数据库主键，也进导出目录名。"""

_DEFAULT_TRAJECTORY_LIMIT = 8 * 1024 * 1024

_SCHEMA = """
CREATE TABLE IF NOT EXISTS quality_checks (
    check_id      TEXT PRIMARY KEY,
    state         TEXT NOT NULL,
    package       TEXT NOT NULL DEFAULT '',
    ability       TEXT NOT NULL DEFAULT '',
    target_skill  TEXT NOT NULL DEFAULT '',
    project_id    TEXT,
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT,
    heartbeat_at  TEXT,
    owner_pid     INTEGER,
    owner_host    TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    progress_json TEXT NOT NULL DEFAULT '{}',
    engine_json   TEXT NOT NULL DEFAULT '{}',
    error_json    TEXT,
    task_json     TEXT NOT NULL,
    facts_json    TEXT,
    report_json   TEXT
);
CREATE INDEX IF NOT EXISTS idx_quality_checks_created
    ON quality_checks (created_at DESC, check_id ASC);
CREATE INDEX IF NOT EXISTS idx_quality_checks_state
    ON quality_checks (state);
"""


@dataclass(frozen=True, slots=True)
class RecoveredTask:
    """一次恢复认领的结果：任务、取证快照与本次是第几次尝试。"""

    task: CheckTask
    facts: PackageFacts
    attempts: int


def _atomic_write(path: Path, text: str) -> None:
    """原子写导出物：临时文件 + replace。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise QualityUnavailableError(f"导出失败: {path} ({exc})") from exc


def _rfc3339(moment: datetime) -> str:
    """与 :func:`utc_now` 同形状的时刻文本，保证字符串可直接比较。"""

    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def host_name() -> str:
    """本机主机名：判断"这个 pid 是不是本机的"时用。"""

    return socket.gethostname()


def process_alive(pid: int) -> bool:
    """判断一个本机 pid 是否还活着。

    判不了就返回 True（宁可等租约，也不要误抢活进程的任务）。Windows 上不能用
    ``os.kill(pid, 0)``——那会真的调用 TerminateProcess，所以走 ``OpenProcess``。
    """

    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if handle:
                kernel32.CloseHandle(handle)
                return True
            return kernel32.GetLastError() == 5  # 拒绝访问 = 进程存在
        except Exception:  # noqa: BLE001 - 探测失败按"活着"处理
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _loads(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _migrate(connection: sqlite3.Connection) -> None:
    """建表并做向前迁移（``user_version`` 是唯一版本权威）。"""

    version = int(connection.execute("PRAGMA user_version").fetchone()[0] or 0)
    with connection:
        connection.executescript(_SCHEMA)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(quality_checks)")}
        if version < 2 and "owner_host" not in columns:
            connection.execute("ALTER TABLE quality_checks ADD COLUMN owner_host TEXT")
        if version < 3 and "project_id" not in columns:
            connection.execute("ALTER TABLE quality_checks ADD COLUMN project_id TEXT")
        # 索引必须在补列之后建：旧库的建表脚本会先跑，列还不存在。
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_quality_checks_project"
            " ON quality_checks (project_id, created_at DESC, check_id ASC)"
        )
        connection.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")


class CheckStore:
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

    # ── 写入 ──

    def create(
        self, task: CheckTask, facts: PackageFacts, *, state: CheckState = CheckState.QUEUED
    ) -> Path:
        """插入一条任务行（含输入快照与取证），返回导出目录。

        Args:
            task: 检查任务
            facts: 取证快照
            state: 初始状态。``queued`` 表示立即执行（带租约）；``pending`` 表示
                等用户显式启动（无租约，恢复扫描与 worker 都不会认领它）

        Raises:
            QualityUnavailableError: 任务库不可用或 ``check_id`` 冲突
        """

        self._require_id(task.check_id)
        connection = self._db()
        claimed = state is not CheckState.PENDING
        try:
            with connection:
                connection.execute(
                    "INSERT INTO quality_checks"
                    " (check_id, state, package, ability, target_skill, project_id, created_at,"
                    "  heartbeat_at, owner_pid, owner_host, task_json, facts_json)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        task.check_id,
                        state.value,
                        task.ability.path,
                        f"{task.ability.full_name}@{task.ability.version}",
                        task.target_skill,
                        task.project_id,
                        task.created_at,
                        utc_now() if claimed else None,
                        os.getpid() if claimed else None,
                        host_name() if claimed else None,
                        _json(task.model_dump(mode="json")),
                        _json(facts.model_dump(mode="json")),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise QualityUnavailableError(f"任务已存在: {task.check_id}") from exc
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"写入任务失败: {exc}") from exc
        export_dir = self._export_dir(task.check_id)
        try:
            export_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            # 导出目录不可建只影响轨迹/报告导出，任务本身照常执行。
            logger.warning("导出目录创建失败: %s", export_dir)
        return export_dir

    def write_status(
        self,
        status: CheckStatus,
        *,
        expected_states: tuple[CheckState, ...] | None = None,
        expected_attempts: int | None = None,
    ) -> None:
        """整行覆盖运行态（调用方保证对象完整）。

        Args:
            status: 完整运行态
            expected_states: 可选的 CAS 前置状态；给了就只在这些状态下写入。执行器用它
                避免"任务已被用户结束成 cancelled 之后，迟到的终态又把行改回 running/failed"。
            expected_attempts: 可选的 CAS 前置尝试次数；重试后旧一轮的迟到写入靠它被丢弃。

        Raises:
            QualityNotFoundError: 任务行不存在，或状态已不在 ``expected_states`` 内
        """

        sql = (
            "UPDATE quality_checks SET state=?, started_at=?, finished_at=?,"
            " heartbeat_at=?, owner_pid=?, owner_host=?, attempts=?, progress_json=?,"
            " engine_json=?, error_json=? WHERE check_id=?"
        )
        params: list[object] = [
            status.state.value,
            status.started_at,
            status.finished_at,
            status.heartbeat_at,
            status.owner_pid,
            status.owner_host,
            status.attempts,
            _json(status.progress.model_dump(mode="json")),
            _json(status.engine.model_dump(mode="json")),
            (_json(status.error.model_dump(mode="json")) if status.error is not None else None),
            status.check_id,
        ]
        if expected_states is not None:
            placeholders = ", ".join("?" for _ in expected_states)
            sql += f" AND state IN ({placeholders})"
            params.extend(state.value for state in expected_states)
        if expected_attempts is not None:
            sql += " AND attempts=?"
            params.append(expected_attempts)

        connection = self._db()
        try:
            with connection:
                cursor = connection.execute(sql, tuple(params))
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"写入状态失败: {exc}") from exc
        if cursor.rowcount == 0:
            raise QualityNotFoundError(f"任务不存在或状态已变化: {status.check_id}")

    def touch_heartbeat(self, check_id: str) -> None:
        """刷新心跳（认领租约）；失败不抛，心跳缺失只会让恢复更激进。"""

        try:
            with self._db() as connection:  # type: ignore[union-attr]
                connection.execute(
                    "UPDATE quality_checks SET heartbeat_at=? WHERE check_id=? AND state IN (?, ?)",
                    (utc_now(), check_id, CheckState.QUEUED.value, CheckState.RUNNING.value),
                )
        except sqlite3.Error, QualityUnavailableError:
            return

    def write_report(self, report: CheckReport) -> Path:
        """写入报告（数据库权威）并尽量导出 ``report.yaml``。

        Returns:
            导出文件路径；导出失败时仍返回该路径（文件可能不存在）。
        """

        connection = self._db()
        payload = _json(report.model_dump(mode="json"))
        try:
            with connection:
                cursor = connection.execute(
                    "UPDATE quality_checks SET report_json=? WHERE check_id=?",
                    (payload, report.check_id),
                )
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"写入报告失败: {exc}") from exc
        if cursor.rowcount == 0:
            raise QualityNotFoundError(f"任务不存在: {report.check_id}")
        export = self._export_dir(report.check_id) / REPORT_EXPORT
        try:
            _atomic_write(
                export,
                yaml.safe_dump(
                    report.model_dump(mode="json", by_alias=True, exclude_none=True),
                    allow_unicode=True,
                    sort_keys=False,
                    width=100,
                ),
            )
        except QualityUnavailableError as exc:
            logger.warning("质检报告导出失败（数据库已写入）: %s", exc)
        return export

    def append_trajectory(
        self,
        check_id: str,
        record: dict[str, Any],
        *,
        limit_bytes: int = _DEFAULT_TRAJECTORY_LIMIT,
    ) -> None:
        """追加一条轨迹（JSONL，派生数据）；超限或失败都静默停止。"""

        path = self._export_dir(self._require_id(check_id)) / TRAJECTORY_FILE
        try:
            current = path.stat().st_size if path.exists() else 0
        except OSError:
            current = 0
        if current >= limit_bytes:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(_json(record) + "\n")
        except OSError:
            return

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

    # ── 恢复 ──

    def requeue_orphans(
        self,
        *,
        stale_after_s: int,
        is_live: Callable[[str], bool],
        include_interrupted: bool = False,
    ) -> list[RecoveredTask]:
        """认领"心跳已过期且本进程没有在跑"的任务，重新置为排队。

        单个任务用 CAS 更新（``state`` + ``attempts`` 作为前置条件），因此多个进程
        同时恢复时只有一个能抢到。超过尝试上限的任务直接判失败。

        Args:
            stale_after_s: 心跳过期阈值（秒）
            is_live: 判断某任务在本进程内是否仍有活的执行者
            include_interrupted: 是否也接管 ``interrupted``（优雅关闭留下的任务）。
                常驻 worker 打开它，才能做到"重启后自己接着跑"；查询侧不打开。

        Returns:
            被本进程认领的任务（按创建时间升序，先来先跑）
        """

        connection = self._db()
        cutoff = _rfc3339(datetime.now(UTC) - timedelta(seconds=max(1, stale_after_s)))
        states = [CheckState.QUEUED.value, CheckState.RUNNING.value]
        if include_interrupted:
            states.append(CheckState.INTERRUPTED.value)
        placeholders = ", ".join("?" for _ in states)
        try:
            rows = connection.execute(
                "SELECT check_id, state, attempts, heartbeat_at, owner_pid, owner_host"
                " FROM quality_checks"
                f" WHERE state IN ({placeholders}) ORDER BY created_at ASC",
                states,
            ).fetchall()
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"扫描待恢复任务失败: {exc}") from exc

        local_host = host_name()
        recovered: list[RecoveredTask] = []
        for row in rows:
            check_id = row["check_id"]
            if is_live(check_id):
                continue
            heartbeat = row["heartbeat_at"]
            fresh = bool(heartbeat) and heartbeat > cutoff
            if fresh:
                # 心跳还新鲜时只有一种情况可以立刻抢：同机、且持有者进程已经死了。
                same_host = row["owner_host"] == local_host
                owner_pid = row["owner_pid"]
                dead_on_this_host = (
                    same_host and owner_pid is not None and not process_alive(int(owner_pid))
                )
                if not dead_on_this_host:
                    continue
            attempts = int(row["attempts"]) + 1
            try:
                with connection:
                    if attempts > self._max_attempts:
                        connection.execute(
                            "UPDATE quality_checks SET state=?, finished_at=?, error_json=?,"
                            " heartbeat_at=NULL WHERE check_id=? AND state=? AND attempts=?",
                            (
                                CheckState.FAILED.value,
                                utc_now(),
                                _json(
                                    {
                                        "code": "recovered_attempts_exceeded",
                                        "detail": (
                                            f"任务被中断 {self._max_attempts} 次，不再自动重试"
                                        ),
                                    }
                                ),
                                check_id,
                                row["state"],
                                row["attempts"],
                            ),
                        )
                        continue
                    cursor = connection.execute(
                        "UPDATE quality_checks SET state=?, attempts=?,"
                        " owner_pid=NULL, owner_host=NULL,"
                        " started_at=NULL, finished_at=NULL, heartbeat_at=NULL,"
                        " progress_json='{}', engine_json='{}', error_json=NULL"
                        " WHERE check_id=? AND state=? AND attempts=?",
                        (
                            CheckState.QUEUED.value,
                            attempts,
                            check_id,
                            row["state"],
                            row["attempts"],
                        ),
                    )
                if cursor.rowcount != 1:
                    continue
                task = self.read_task(check_id)
                facts = self.read_facts(check_id)
            except (sqlite3.Error, QualityUnavailableError, QualityNotFoundError) as exc:
                logger.warning("恢复任务 %s 失败: %s", check_id, exc)
                self.mark_failed(check_id, "recovery_failed", str(exc))
                continue
            recovered.append(RecoveredTask(task=task, facts=facts, attempts=attempts))
        return recovered

    def mark_failed(self, check_id: str, code: str, detail: str) -> None:
        """把仍在排队/运行的任务直接判失败（恢复阶段用）。"""

        try:
            with self._db() as connection:  # type: ignore[union-attr]
                connection.execute(
                    "UPDATE quality_checks SET state=?, finished_at=?, heartbeat_at=NULL,"
                    " error_json=? WHERE check_id=? AND state IN (?, ?)",
                    (
                        CheckState.FAILED.value,
                        utc_now(),
                        _json({"code": code, "detail": detail}),
                        check_id,
                        CheckState.QUEUED.value,
                        CheckState.RUNNING.value,
                    ),
                )
        except sqlite3.Error, QualityUnavailableError:
            return

    def mark_cancelled(self, check_id: str) -> CheckStatus:
        """把 pending / queued / running 的任务显式结束为 ``cancelled``。

        这是页面「结束任务」的落库动作：终态、清租约、不留心跳，恢复扫描与 worker
        都不会再认领它（它们只扫 queued / running / interrupted）。

        Raises:
            QualityNotFoundError: 任务不存在
            QualityNotReadyError: 任务已经结束（done / failed / cancelled）
            QualityUnavailableError: 任务库不可用
        """

        try:
            with self._db() as connection:
                cursor = connection.execute(
                    "UPDATE quality_checks SET state=?, finished_at=?, heartbeat_at=NULL,"
                    " owner_pid=NULL, owner_host=NULL, progress_json='{}'"
                    " WHERE check_id=? AND state IN (?, ?, ?)",
                    (
                        CheckState.CANCELLED.value,
                        utc_now(),
                        check_id,
                        CheckState.PENDING.value,
                        CheckState.QUEUED.value,
                        CheckState.RUNNING.value,
                    ),
                )
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"结束任务失败: {exc}") from exc
        if cursor.rowcount != 1:
            row = self._require_row(check_id)
            state = str(row["state"])
            raise QualityNotReadyError(f"任务当前状态不可结束: {state}", state=state)
        return self.read_status(check_id)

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

    # ── 显式启动（页面上点「启动」） ──

    def claim_for_start(self, check_id: str) -> RecoveredTask:
        """把一条"待启动/被中断"的任务推进队列，返回执行所需的快照。

        与 :meth:`requeue_orphans` 的区别：这里由用户显式触发单条任务，不做扫描，
        并且拒绝"已被活进程持有"的任务，避免同一条任务被跑两遍。

        Args:
            check_id: 任务 id

        Raises:
            QualityNotFoundError: 任务不存在
            QualityNotReadyError: 状态不可启动、已被认领，或重试次数用尽
        """

        row = self._require_row(check_id)
        try:
            state = CheckState(row["state"])
        except ValueError as exc:
            raise QualityNotFoundError(f"任务状态损坏: {check_id}") from exc
        if state not in (CheckState.PENDING, CheckState.QUEUED, CheckState.INTERRUPTED):
            raise QualityNotReadyError(f"任务当前状态不可启动: {state}", state=state.value)

        attempts_before = int(row["attempts"] or 0)
        attempts = attempts_before if state is CheckState.PENDING else attempts_before + 1
        if state is not CheckState.PENDING:
            if self._held_by_live_owner(row):
                raise QualityNotReadyError("任务已被其它执行者认领", state=state.value)
            if attempts > self._max_attempts:
                self._mark_exhausted(check_id, str(row["state"]), attempts_before)
                raise QualityNotReadyError(
                    "任务重试次数已用尽，请新建检查任务",
                    state=CheckState.FAILED.value,
                )

        try:
            with self._db() as connection:
                cursor = connection.execute(
                    "UPDATE quality_checks SET state=?, attempts=?, owner_pid=?,"
                    " owner_host=?, heartbeat_at=?, started_at=NULL, finished_at=NULL,"
                    " progress_json='{}', engine_json='{}', error_json=NULL"
                    " WHERE check_id=? AND state=? AND attempts=?",
                    (
                        CheckState.QUEUED.value,
                        attempts,
                        os.getpid(),
                        host_name(),
                        utc_now(),
                        check_id,
                        row["state"],
                        row["attempts"],
                    ),
                )
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"启动任务失败: {exc}") from exc
        if cursor.rowcount != 1:
            raise QualityNotReadyError("任务状态已变化，请刷新后重试", state=state.value)
        return RecoveredTask(
            task=self.read_task(check_id),
            facts=self.read_facts(check_id),
            attempts=attempts,
        )

    def claim_for_retry(
        self, check_id: str, *, task: CheckTask, facts: PackageFacts
    ) -> RecoveredTask:
        """把一条 ``failed`` 任务按新快照重新推进队列（从头重跑）。

        与 :meth:`claim_for_start` 的区别：重试必须重新装配任务与取证，因此调用方
        先按包当前内容 ``build_task``，这里只负责 CAS 写入新快照并重置运行态。

        Args:
            check_id: 任务 id
            task: 重新装配后的任务快照
            facts: 重新采集的取证快照

        Raises:
            QualityNotFoundError: 任务不存在
            QualityNotReadyError: 状态不是 failed、已被持有，或重试次数用尽
            QualityUnavailableError: 任务库不可用
        """

        row = self._require_row(check_id)
        try:
            state = CheckState(row["state"])
        except ValueError as exc:
            raise QualityNotFoundError(f"任务状态损坏: {check_id}") from exc
        if state not in (CheckState.FAILED, CheckState.CANCELLED):
            raise QualityNotReadyError(f"任务当前状态不可重试: {state}", state=state.value)
        if self._held_by_live_owner(row):
            raise QualityNotReadyError("任务已被其它执行者认领", state=state.value)

        attempts_before = int(row["attempts"] or 0)
        attempts = attempts_before + 1
        if attempts > self._max_attempts:
            self._mark_exhausted(check_id, str(row["state"]), attempts_before)
            raise QualityNotReadyError(
                "任务重试次数已用尽，请新建检查任务",
                state=CheckState.FAILED.value,
            )

        try:
            with self._db() as connection:
                cursor = connection.execute(
                    "UPDATE quality_checks SET state=?, attempts=?, package=?, ability=?,"
                    " target_skill=?, project_id=?, owner_pid=?, owner_host=?, heartbeat_at=?,"
                    " started_at=NULL, finished_at=NULL, progress_json='{}',"
                    " engine_json='{}', error_json=NULL, report_json=NULL,"
                    " task_json=?, facts_json=? WHERE check_id=? AND state=? AND attempts=?",
                    (
                        CheckState.QUEUED.value,
                        attempts,
                        task.ability.path,
                        f"{task.ability.full_name}@{task.ability.version}",
                        task.target_skill,
                        task.project_id,
                        os.getpid(),
                        host_name(),
                        utc_now(),
                        _json(task.model_dump(mode="json")),
                        _json(facts.model_dump(mode="json")),
                        check_id,
                        row["state"],
                        row["attempts"],
                    ),
                )
        except sqlite3.Error as exc:
            raise QualityUnavailableError(f"启动任务失败: {exc}") from exc
        if cursor.rowcount != 1:
            raise QualityNotReadyError("任务状态已变化，请刷新后重试", state=state.value)
        return RecoveredTask(task=task, facts=facts, attempts=attempts)

    @staticmethod
    def _held_by_live_owner(row: sqlite3.Row) -> bool:
        """该行是否仍被一个活着的执行者持有（心跳 60 秒内且持有者还能响应）。"""

        heartbeat = row["heartbeat_at"]
        if not heartbeat:
            return False
        try:
            moment = datetime.fromisoformat(heartbeat.replace("Z", "+00:00"))
        except ValueError:
            return False
        if (datetime.now(UTC) - moment).total_seconds() > 60:
            return False
        owner_host = row["owner_host"]
        owner_pid = row["owner_pid"]
        if owner_host == host_name() and owner_pid is not None:
            return process_alive(int(owner_pid))
        return True

    def _mark_exhausted(self, check_id: str, state: str, attempts: int) -> None:
        """把重试次数用尽的任务写成失败（CAS，避免覆盖别人刚写的结果）。"""

        try:
            with self._db() as connection:
                connection.execute(
                    "UPDATE quality_checks SET state=?, finished_at=?, heartbeat_at=NULL,"
                    " error_json=? WHERE check_id=? AND state=? AND attempts=?",
                    (
                        CheckState.FAILED.value,
                        utc_now(),
                        _json(
                            {
                                "code": "recovered_attempts_exceeded",
                                "detail": f"任务被中断 {self._max_attempts} 次，不再自动重试",
                            }
                        ),
                        check_id,
                        state,
                        attempts,
                    ),
                )
        except sqlite3.Error, QualityUnavailableError:
            return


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
