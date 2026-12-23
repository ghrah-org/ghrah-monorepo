# SPDX-License-Identifier: Apache-2.0
"""按发布持有目标引用，借用、归还和排空均不修改登记事实。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from functools import partial

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient

from ..entity.context import RegistryError
from ..entity.gateway import CallOutcome
from ..forward import invoke

_LOG = logging.getLogger(__name__)
DRAIN_SECONDS = 1.0
RPC_SECONDS = 4.0
type Invoke = Callable[..., Awaitable[CallOutcome]]


class _Target:
    def __init__(self, handle: str) -> None:
        self.handle = handle
        self.inflight = 0
        self.idle = asyncio.Event()


class KernelTargets:
    """只按精确发布编号访问目标。关闭旧目标不会把在途请求转给新发布。"""

    def __init__(self, caller: KernelClient) -> None:
        self._caller = caller
        self._active: dict[str, _Target] = {}
        self._opening: dict[str, asyncio.Task] = {}
        self._closing: set[asyncio.Task] = set()

    async def _open(self, target: str, actions: tuple[str, ...]) -> dict:
        # 同时约束等待 SDK 请求槽的时间。外层取消时仍由此任务接收迟到回执。
        async with asyncio.timeout(RPC_SECONDS):
            return await self._caller.open_receipt(target, actions=list(actions))

    async def prepare(self, publication: str, target: str, actions: tuple[str, ...]) -> str:
        """打开时保留任务，确保外层取消后仍能处理迟到的句柄。"""
        task = asyncio.create_task(self._open(target, actions))
        self._opening[publication] = task
        try:
            receipt = await asyncio.shield(task)
        except RemoteError as exc:
            raise RegistryError(exc.code, "目标拒绝打开") from exc
        except OSError as exc:
            raise RegistryError("PROVIDER_UNAVAILABLE", "目标服务不可用") from exc
        finally:
            if task.done() and (task.cancelled() or task.exception() is not None):
                self._opening.pop(publication, None)
        if self._opening.pop(publication, None) is None:
            # 停机先认领了本次打开，迟到回执由回收任务处理。
            raise RegistryError("PROVIDER_UNAVAILABLE", "目标已停止接纳")
        self._active[publication] = _Target(receipt["handle_id"])
        return receipt["domain_id"]

    @contextmanager
    def borrow(self, publication: str) -> Iterator[Invoke]:
        """只把绑定原句柄的调用函数交给 HTTP 适配器。"""
        target = self._active[publication]
        target.inflight += 1
        target.idle.clear()
        try:
            yield partial(invoke, self._caller, target.handle)
        finally:
            target.inflight -= 1
            if not target.inflight:
                target.idle.set()

    def inflight(self, publication: str) -> int:
        """查询仍可借用的目标当前在途数。"""
        return self._active[publication].inflight

    async def _close(self, key: str, target: _Target) -> None:
        try:
            if target.inflight:
                try:
                    await asyncio.wait_for(target.idle.wait(), DRAIN_SECONDS)
                except TimeoutError:
                    _LOG.warning("目标未排空 publication=%s inflight=%s", key, target.inflight)
        finally:
            try:
                async with asyncio.timeout(RPC_SECONDS):
                    await self._caller.close(target.handle)
            except (OSError, RemoteError) as exc:
                _LOG.warning("关闭目标失败 publication=%s reason=%s", key, type(exc).__name__)

    async def _late(self, key: str, opening: asyncio.Task) -> None:
        try:
            receipt = await opening
        except OSError, RemoteError:
            return
        await self._close(key, _Target(receipt["handle_id"]))

    async def retire(self, publication: str) -> None:
        """先移出可借用集合。取消时由宿主追踪迟到的清理。"""
        opening = self._opening.pop(publication, None)
        target = self._active.pop(publication, None)
        if opening is not None:
            task = asyncio.create_task(self._late(publication, opening))
        elif target is not None:
            task = asyncio.create_task(self._close(publication, target))
        else:
            return
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)
        if opening is None:
            await asyncio.shield(task)

    async def close(self) -> None:
        """Provider 停止后并行回收目标和迟到任务，最终由调用连接兜底释放。"""
        await asyncio.gather(*(self.retire(key) for key in (*self._active, *self._opening)))
        if self._closing:
            await asyncio.gather(*self._closing)
