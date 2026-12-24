# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""任务行的写入持久化 mixin：创建、运行态覆盖、心跳、失败与显式结束。"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from ghrah.subject.quality.errors import (
    QualityNotFoundError,
    QualityNotReadyError,
    QualityUnavailableError,
)
from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import CheckState, CheckStatus, CheckTask, utc_now
from ghrah.subject.quality.store_schema import _json, host_name

logger = logging.getLogger(__name__)


class _TaskStoreMixin:
    """任务写入方法；依赖宿主 :class:`CheckStore` 的连接与行读取辅助。"""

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
