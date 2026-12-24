# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查服务的任务库获取与遗留任务恢复 mixin。"""

from __future__ import annotations

from pathlib import Path

from ghrah.subject.quality.errors import QualityCheckError
from ghrah.subject.quality.store import CheckStore

__all__ = ["_RecoveryMixin"]


class _RecoveryMixin:
    """按 root 复用任务库，并在首次访问或显式调用时认领遗留任务。"""

    # ── 任务库与恢复 ──

    def _store(self, root: str | Path) -> CheckStore:
        """按 root 复用任务库连接（同一进程内一个 root 一个连接）。"""

        path = Path(root)
        store = self._stores.get(path)
        if store is None:
            store = CheckStore(path, max_attempts=self._settings.max_attempts)
            self._stores[path] = store
        return store

    async def _ensure_ready(self, root: str | Path) -> CheckStore:
        """打开任务库，并在每个 root 的首次访问时认领遗留任务。

        这就是"容灾"的落点：进程崩溃后任务行还在，下一次有人用到这个 root（创建、
        查询，或显式 ``recover``）时，心跳过期的任务会被重新排队执行。认领用 CAS，
        多个进程同时启动也只有一个能抢到。
        """

        store = self._store(root)
        key = Path(root)
        if key not in self._recovered:
            self._recovered.add(key)
            self._recover_once(store)
        return store

    def _recover_once(self, store: CheckStore, *, include_interrupted: bool = False) -> int:
        """认领并重新调度遗留任务，返回成功排队的数量。"""

        scheduled = 0
        for recovered in store.requeue_orphans(
            # 下限与 runner 的过期夹取保持一致（runner.py 同样夹到 60s），
            # 否则配置小于 60 时会出现"查询说还在跑、恢复却已认领"的分裂。
            stale_after_s=max(60, self._settings.stale_after_s),
            is_live=self._runner.live,
            include_interrupted=include_interrupted,
        ):
            try:
                engine = self._make_engine(recovered.task, store)
            except QualityCheckError as exc:
                store.mark_failed(recovered.task.check_id, exc.code, str(exc))
                continue
            except Exception as exc:  # noqa: BLE001 - 恢复失败不许拖垮调用方
                store.mark_failed(
                    recovered.task.check_id,
                    "recovery_failed",
                    f"{type(exc).__name__}: {exc}",
                )
                continue
            try:
                self._runner.submit(
                    task=recovered.task,
                    facts=recovered.facts,
                    store=store,
                    engine=engine,
                    attempts=recovered.attempts,
                )
            except RuntimeError as exc:  # runner 已关闭：任务交不出去，判失败而不是丢行
                store.mark_failed(recovered.task.check_id, "runner_closed", str(exc))
                continue
            scheduled += 1
        return scheduled

    async def recover(self, *, root: str | Path, include_interrupted: bool = False) -> int:
        """显式触发一次恢复，返回本次认领并重新排队的任务数。

        任务库第一次被访问时会自动恢复；这个入口给装配层在启动阶段显式调用，
        不必等第一个请求到来。常驻 worker 会反复调用它，并打开
        ``include_interrupted`` 以接管优雅关闭留下的任务。

        Args:
            root: 任务存储根目录
            include_interrupted: 是否接管 ``interrupted`` 状态的任务
        """

        return self._recover_once(self._store(root), include_interrupted=include_interrupted)
