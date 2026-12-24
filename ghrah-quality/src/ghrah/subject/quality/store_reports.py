# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""报告与轨迹的导出 mixin：数据库是权威，磁盘导出物可重建。"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

import yaml
from ghrah.subject.quality.errors import QualityNotFoundError, QualityUnavailableError
from ghrah.subject.quality.models import CheckReport
from ghrah.subject.quality.store_schema import (
    _DEFAULT_TRAJECTORY_LIMIT,
    REPORT_EXPORT,
    TRAJECTORY_FILE,
    _atomic_write,
    _json,
)

logger = logging.getLogger(__name__)


class _ReportStoreMixin:
    """报告双写与轨迹追加；依赖宿主 :class:`CheckStore` 的连接与导出目录。"""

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
