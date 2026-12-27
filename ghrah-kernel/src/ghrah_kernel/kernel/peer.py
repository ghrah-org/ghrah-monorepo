# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""内核到受管服务的连接。只有内核生成的取消通知使用独立名额。"""

import asyncio
import time

from ..client import RpcClient
from ..endpoint import AsyncEndpoint, Endpoint, NonblockingEndpoint


class ControlStats:
    """只保留本次启动的计数与最近一次通知耗时，不保留业务身份和正文。"""

    def __init__(self):
        self.write_timeouts = 0
        self.active = 0
        self.acknowledged = 0
        self.failed = 0
        self.obsolete = 0
        self.last = None

    def watch(self, endpoint: Endpoint) -> None:
        """只在内核拥有的收发端启用写期限。"""
        if isinstance(endpoint, (AsyncEndpoint, NonblockingEndpoint)):
            endpoint.write_timeout_handler = self._stalled

    def _stalled(self):
        self.write_timeouts += 1


class ProviderPeer(RpcClient):
    def __init__(self, endpoint: Endpoint, stats: ControlStats | None = None):
        super().__init__(endpoint)
        self._cancel_slot = asyncio.Lock()
        self.stats = stats or ControlStats()
        self.stats.watch(endpoint)

    async def _read_responses(self) -> None:
        try:
            await super()._read_responses()
        finally:
            # 对端半关闭也必须唤醒本端仍在写的任务。
            await self.endpoint.aclose()

    async def cancel_invocation(
        self, scheme_id: str, invocation_id: str, worker: asyncio.Future
    ) -> None:
        """名额和写锁共享排队预算，回执预算从整帧发送完成后开始。"""
        if worker.done():
            return
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        budget = asyncio.timeout(4)
        phase = "slot"
        since = time.monotonic_ns()
        sample = dict(slot_us=None, queue_us=None, write_us=None, reply_us=None)

        def advance(next_phase):
            nonlocal phase, since
            now = time.monotonic_ns()
            sample[phase + "_us"] = (now - since) // 1000
            phase, since = next_phase, now

        def stop_waiting(_):
            if phase in ("slot", "queue"):
                task.cancel()

        def commit(_):
            # 非阻塞端点的实际提交可能运行在独立的写任务中。
            if worker.done() or task.cancelling() or phase != "queue":
                raise asyncio.CancelledError
            budget.reschedule(None)
            advance("write")

        def sent():
            advance("reply")
            budget.reschedule(loop.time() + 0.2)

        self.stats.active += 1
        status = "disconnected"
        worker.add_done_callback(stop_waiting)
        try:
            async with budget, self._cancel_slot:
                advance("queue")
                reply = await self._exchange(
                    {"op": "cancel", "scheme_id": scheme_id, "invocation_id": invocation_id},
                    timeout=None,
                    prepare=commit,
                    sent=sent,
                )
                status = "rejected" if reply.error else "acknowledged"
        except TimeoutError:
            status = phase + "_timeout"
            raise
        except asyncio.CancelledError:
            if self._failure is None:
                status = "obsolete" if worker.done() else "interrupted"
            raise
        finally:
            advance("done")
            worker.remove_done_callback(stop_waiting)
            self.stats.active -= 1
            if status == "acknowledged":
                self.stats.acknowledged += 1
            elif status == "obsolete":
                self.stats.obsolete += 1
            else:
                self.stats.failed += 1
            self.stats.last = {"status": status, **sample}
