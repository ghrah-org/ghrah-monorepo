# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""任务库 schema、常量与进程级小工具（供 store 各持久化 mixin 共用）。"""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghrah.subject.quality.errors import QualityUnavailableError
from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import CheckTask

__all__ = [
    "DB_FILE",
    "REPORT_EXPORT",
    "TRAJECTORY_FILE",
    "RecoveredTask",
    "_atomic_write",
    "_rfc3339",
    "_json",
    "_loads",
    "_migrate",
    "host_name",
    "process_alive",
]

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
