# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""后台任务宿主：并发、心跳与状态投影。

请求/响应平面里塞长任务，必须回答"任务归谁管"：

- 任务由 runner 持有（不在任何请求的栈上），``aclose`` 时取消并落盘 ``interrupted``；
- runner 自己**不做接管**：运行期它只负责刷心跳（认领租约）；
- 进程重启后的续跑由 ``QualityCheckService`` 在首次访问任务库时按心跳认领，
  查询侧只做投影，绝不假装一个没人管的任务还在跑。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from datetime import UTC, datetime

from ghrah.subject.quality.checks import SKILL_CHECKS
from ghrah.subject.quality.engine.base import CheckEngine, EngineEvent
from ghrah.subject.quality.errors import QualityBudgetExceededError, QualityCheckError
from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import (
    CheckState,
    CheckStatus,
    CheckTask,
    EngineProgress,
    ErrorInfo,
    Progress,
    utc_now,
)
from ghrah.subject.quality.report import build_report
from ghrah.subject.quality.store import CheckStore, host_name

__all__ = ["CheckRunner"]

_ITEMS_TOTAL = len(SKILL_CHECKS)


class CheckRunner:
    """在进程内调度检查任务。

    Args:
        concurrency: 同时运行的任务数上限（默认 1；模型调用串行更稳）
        stale_after_s: 跨进程 ``running`` 的过期阈值（秒）
    """

    def __init__(
        self,
        *,
        concurrency: int = 1,
        stale_after_s: int = 1800,
        heartbeat_interval_s: float | None = None,
    ) -> None:
        self._concurrency = max(1, concurrency)
        self._stale_after_s = max(60, stale_after_s)
        self._heartbeat_interval_s = (
            heartbeat_interval_s
            if heartbeat_interval_s is not None
            else max(5.0, min(30.0, self._stale_after_s / 3))
        )
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._semaphore = asyncio.Semaphore(self._concurrency)
        self._closing = False

    # ── 生命周期 ──

    def submit(
        self,
        *,
        task: CheckTask,
        facts: PackageFacts,
        store: CheckStore,
        engine: CheckEngine,
        attempts: int = 0,
    ) -> None:
        """登记并调度一次检查（立即返回）。

        Args:
            task: 检查任务
            facts: 取证快照（恢复执行时来自任务库）
            store: 任务库
            engine: 判定引擎
            attempts: 本次是第几次尝试（1 表示首次；恢复认领会带更大的值）
        """

        if self._closing:
            raise RuntimeError("runner 已关闭，拒绝新任务")
        worker = asyncio.create_task(
            self._run(
                task=task,
                facts=facts,
                store=store,
                engine=engine,
                attempts=attempts,
            ),
            name=f"quality-check:{task.check_id}",
        )
        self._tasks[task.check_id] = worker

        def _forget(done: asyncio.Task[None]) -> None:
            # 只清理自己：结束/取消后立刻重试时，旧 worker 的 done 回调不能把新 worker
            # 从表里删掉，否则 project_state 会把正在跑的任务误投影成 interrupted。
            if self._tasks.get(task.check_id) is done:
                self._tasks.pop(task.check_id, None)

        worker.add_done_callback(_forget)

    async def aclose(self) -> None:
        """取消全部在跑任务并等待退出（幂等）。"""

        self._closing = True
        workers = list(self._tasks.values())
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self._tasks.clear()

    def live(self, check_id: str) -> bool:
        """本进程内是否真的有一个在跑的任务。"""

        worker = self._tasks.get(check_id)
        return worker is not None and not worker.done()

    def cancel(self, check_id: str) -> bool:
        """取消本进程内的任务；返回是否真的取消了（不在本进程则为 False）。

        取消是协程级的：引擎里的模型请求会收到 CancelledError，随即退出。调用方还需要
        把任务行写成 ``cancelled``——这里的 ``_run`` 兜底只会写 ``interrupted``，而它是
        可被 worker 自动接管的，用户主动结束必须落在终态。
        """

        worker = self._tasks.get(check_id)
        if worker is None or worker.done():
            return False
        worker.cancel()
        return True

    # ── 状态投影 ──

    def project_state(self, status: CheckStatus) -> CheckState:
        """把磁盘状态投影成本次查询应看到的状态。

        - 本进程 ``running`` 且任务确实在跑 → ``running``；
        - 本进程 ``running`` 但任务已不在 → ``interrupted``（进程内丢失，绝不假装在跑）；
        - 其它进程 ``running``：心跳未过期 → ``running``，过期 → ``stale``（恢复由重启后的
          认领负责，查询本身不抢任务）。
        """

        return self.resolve_state(
            check_id=status.check_id,
            state=status.state,
            owner_pid=status.owner_pid,
            started_at=status.started_at,
            heartbeat_at=status.heartbeat_at,
        )

    def resolve_state(
        self,
        *,
        check_id: str,
        state: CheckState,
        owner_pid: int | None,
        started_at: str | None,
        heartbeat_at: str | None = None,
    ) -> CheckState:
        """状态解析的底层实现（列表投影也走这里，避免两套语义）。

        新鲜度优先看心跳：只有心跳缺失时才退回 ``started_at``。
        """

        if state is not CheckState.RUNNING:
            return state
        if owner_pid == os.getpid():
            return CheckState.RUNNING if self.live(check_id) else CheckState.INTERRUPTED
        # 新鲜度优先看心跳：长任务可能跑几十分钟，started_at 不能代表"还活着"。
        if self._age_seconds(heartbeat_at or started_at) > self._stale_after_s:
            return CheckState.STALE
        return CheckState.RUNNING

    def _age_seconds(self, moment_text: str | None) -> float:
        """时刻文本距现在的秒数；缺失或不可解析时按"很旧"处理。"""

        if not moment_text:
            return float("inf")
        try:
            moment = datetime.fromisoformat(moment_text.replace("Z", "+00:00"))
        except ValueError:
            return float("inf")
        return (datetime.now(UTC) - moment).total_seconds()

    async def _heartbeat_loop(self, store: CheckStore, check_id: str) -> None:
        """运行期心跳：让别的进程知道这个任务还有人在管。"""

        while True:
            await asyncio.sleep(self._heartbeat_interval_s)
            store.touch_heartbeat(check_id)

    # ── 执行 ──

    async def _run(
        self,
        *,
        task: CheckTask,
        facts: PackageFacts,
        store: CheckStore,
        engine: CheckEngine,
        attempts: int = 0,
    ) -> None:
        """执行一次检查：写状态 → 跑引擎 → 写报告 → 写终态。

        兜底状态先于并发闸门创建：任务在**排队阶段**被取消时，任务库里不能留下一个
        永远停在 ``queued`` 的"即将开跑"假象——那和谎报 ``running`` 一样会让人白等。

        心跳在**取闸门之前**就启动：排队可能很久，期间别让别的进程把任务当成僵尸抢走。
        """

        status = self._queued(task, attempts)
        heartbeat = asyncio.create_task(
            self._heartbeat_loop(store, task.check_id),
            name=f"quality-heartbeat:{task.check_id}",
        )
        try:
            async with self._semaphore:
                status = self._started(store, task, attempts)
                outcome = await engine.run(
                    task=task,
                    facts=facts,
                    budget=task.budget,
                    on_event=lambda event: self._on_event(store, status, event),
                )
                report = build_report(
                    task=task,
                    items=outcome.items,
                    engine=outcome.engine,
                    reproducible=False,
                )
                store.write_report(report)
                self._finished(
                    store,
                    status,
                    CheckState.DONE,
                    engine=EngineProgress(
                        turns=outcome.engine.turns,
                        tool_calls=outcome.engine.tool_calls,
                        input_tokens=outcome.engine.input_tokens,
                        output_tokens=outcome.engine.output_tokens,
                        model=outcome.engine.model,
                    ),
                )
        except asyncio.CancelledError:
            self._finished(
                store,
                status,
                CheckState.INTERRUPTED,
                error=ErrorInfo(code="interrupted", detail="端口关闭，任务被取消"),
            )
            raise
        except QualityBudgetExceededError as exc:
            self._finished(
                store,
                status,
                CheckState.FAILED,
                error=ErrorInfo(code=exc.code, detail=str(exc)),
            )
        except QualityCheckError as exc:
            self._finished(
                store,
                status,
                CheckState.FAILED,
                error=ErrorInfo(code=exc.code, detail=str(exc)),
            )
        except Exception as exc:  # noqa: BLE001 - 任何陌生异常都不许穿出后台任务
            self._finished(
                store,
                status,
                CheckState.FAILED,
                error=ErrorInfo(code="internal", detail=f"{type(exc).__name__}: {exc}"),
            )
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(heartbeat, return_exceptions=True)

    @staticmethod
    def _queued(task: CheckTask, attempts: int = 0) -> CheckStatus:
        """兜底状态：与任务库里的初始行一致，供"排队阶段被取消"时落终态。"""

        return CheckStatus(
            check_id=task.check_id,
            state=CheckState.QUEUED,
            created_at=task.created_at,
            owner_pid=os.getpid(),
            owner_host=host_name(),
            heartbeat_at=utc_now(),
            attempts=attempts,
        )

    def _started(self, store: CheckStore, task: CheckTask, attempts: int = 0) -> CheckStatus:
        """把任务置为 running 并返回内存中的状态对象。"""

        now = utc_now()
        status = CheckStatus(
            check_id=task.check_id,
            state=CheckState.RUNNING,
            progress=Progress(items_total=_ITEMS_TOTAL, items_done=0, current="start"),
            created_at=task.created_at,
            started_at=now,
            heartbeat_at=now,
            owner_pid=os.getpid(),
            owner_host=host_name(),
            attempts=attempts,
        )
        store.write_status(
            status,
            expected_states=(CheckState.QUEUED,),
            expected_attempts=status.attempts,
        )
        return status

    def _on_event(self, store: CheckStore, status: CheckStatus, event: EngineEvent) -> None:
        """把引擎事件投影进状态（每轮/每次工具调用写一次，代价可忽略）。"""

        status.engine.turns = max(status.engine.turns, event.turns)
        status.engine.tool_calls = max(status.engine.tool_calls, event.tool_calls)
        status.progress.current = event.detail
        status.heartbeat_at = utc_now()
        if event.kind == "submit":
            status.progress.items_done = status.progress.items_total
        try:
            store.write_status(
                status,
                expected_states=(CheckState.QUEUED, CheckState.RUNNING),
                expected_attempts=status.attempts,
            )
        except QualityCheckError:
            return

    def _finished(
        self,
        store: CheckStore,
        status: CheckStatus,
        state: CheckState,
        *,
        engine: EngineProgress | None = None,
        error: ErrorInfo | None = None,
    ) -> None:
        """写终态；写失败只能吞掉（任务已经结束，没有第二次机会）。"""

        status.state = state
        status.finished_at = utc_now()
        status.progress.current = ""
        status.heartbeat_at = None
        status.owner_host = None
        """终态不再持有租约：心跳为空，任何恢复扫描都不会再抢这个任务。"""
        if engine is not None:
            status.engine = engine
        if error is not None:
            status.error = error
        if state is CheckState.DONE:
            status.progress.items_done = status.progress.items_total
        try:
            store.write_status(
                status,
                expected_states=(CheckState.QUEUED, CheckState.RUNNING),
                expected_attempts=status.attempts,
            )
        except QualityCheckError:
            return

    async def wait_idle(self, *, timeout_s: float | None = None) -> bool:
        """等本进程手上的任务全部结束。

        Args:
            timeout_s: 最长等待秒数；``None`` 表示一直等

        Returns:
            ``True`` 表示空闲（没有在跑的任务）；``False`` 表示超时
        """

        loop = asyncio.get_running_loop()
        deadline = None if timeout_s is None else loop.time() + timeout_s
        while True:
            pending = [worker for worker in self._tasks.values() if not worker.done()]
            if not pending:
                return True
            if deadline is not None and loop.time() >= deadline:
                return False
            await asyncio.sleep(0.02)
