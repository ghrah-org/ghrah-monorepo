# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""崩溃恢复与显式启动/重试的认领 mixin：全部走行级 CAS 与租约判定。"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from ghrah.subject.quality.errors import (
    QualityNotFoundError,
    QualityNotReadyError,
    QualityUnavailableError,
)
from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import CheckState, CheckTask, utc_now
from ghrah.subject.quality.store_schema import (
    RecoveredTask,
    _json,
    _rfc3339,
    host_name,
    process_alive,
)

logger = logging.getLogger(__name__)


class _RecoveryStoreMixin:
    """恢复扫描、显式启动与失败重试；依赖宿主 :class:`CheckStore` 的连接与读取辅助。"""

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

        重试次数不设上限：这是用户显式动作，失败往往来自模型/环境，靠次数上限挡住
        只会逼用户新建任务；``attempts`` 仍然自增，只用于展示"重跑了几次"。

        Args:
            check_id: 任务 id
            task: 重新装配后的任务快照
            facts: 重新采集的取证快照

        Raises:
            QualityNotFoundError: 任务不存在
            QualityNotReadyError: 状态不是 failed，或任务被其它活进程持有
            QualityUnavailableError: 任务库不可用
        """

        row = self._require_row(check_id)
        try:
            state = CheckState(row["state"])
        except ValueError as exc:
            raise QualityNotFoundError(f"任务状态损坏: {check_id}") from exc
        if state is not CheckState.FAILED:
            raise QualityNotReadyError(f"任务当前状态不可重试: {state}", state=state.value)
        if self._held_by_live_owner(row):
            raise QualityNotReadyError("任务已被其它执行者认领", state=state.value)

        attempts_before = int(row["attempts"] or 0)
        attempts = attempts_before + 1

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
