"""按持久请求号轮询未登记意图。查证端口不提供创建能力。"""

import asyncio
from collections.abc import Callable

from ...entity.common import SubjectError
from ...entity.creation import CoreReceipt, Intent
from ...entity.project_agents import ProjectAgentCreateOutputDTO
from .ports import CreationReader
from .registry import CreationRegistry


class CreationRecovery:
    """前台和后台共享同一查证和登记过程。未查到只代表此刻的快照。"""

    def __init__(
        self, registry: CreationRegistry, reader: CreationReader | None, *, batch_size: int = 8
    ) -> None:
        self._registry = registry
        self._reader = reader
        self._batch_size = batch_size
        self._after: str | None = None
        self._retry: dict[str, tuple[float, int]] = {}
        self._checks: dict[str, asyncio.Future[ProjectAgentCreateOutputDTO | None]] = {}
        self._foreground: set[str] = set()

    def begin(self, key: str) -> None:
        """前台持有该键时，后台跳过同一请求，包括远端提交尚未返回的时间。"""
        self._foreground.add(key)

    def end(self, key: str) -> None:
        """允许后续轮询重新查看未完成的请求。"""
        self._foreground.discard(key)
        self._retry.pop(key, None)

    async def confirm(self, intent: Intent) -> ProjectAgentCreateOutputDTO | None:
        """严格查证原请求。只有发起登记的一方报告该次写入。"""
        key = intent.payload.request_id
        if other := self._checks.get(key):
            result = await asyncio.shield(other)
            return ProjectAgentCreateOutputDTO(result.value, False) if result else None
        future = self._checks[key] = asyncio.get_running_loop().create_future()
        try:
            result = await self._confirm(intent)
            future.set_result(result)
            return result
        except asyncio.CancelledError:
            future.cancel()
            raise
        except Exception as exc:
            future.set_exception(exc)
            future.exception()
            raise
        finally:
            del self._checks[key]

    async def _confirm(self, intent: Intent) -> ProjectAgentCreateOutputDTO | None:
        if self._reader is None:
            raise SubjectError("LOOKUP_DISABLED", "创建查证已停用")
        try:
            async with asyncio.timeout(5):
                committed = await self._reader.lookup_creation(intent.payload.request_id)
        except TimeoutError as exc:
            raise SubjectError("LOOKUP_UNAVAILABLE", "创建查证超时") from exc
        if committed is None:
            return None
        if committed.request_id != intent.payload.request_id:
            raise SubjectError("LOOKUP_INVALID", "创建查证请求号不符")
        if committed.retirement_state != "live":
            raise SubjectError("AGENT_RETIRED", "原 Agent 已进入退役流程，停止登记")
        return self._registry.register(
            intent, CoreReceipt(committed.request_id, committed.agent_id, "NO_EFFECT")
        )

    async def scan(self, report: Callable[[str, str], None]) -> None:
        """每轮只取一页键。逐条重读，失败按键退避，页尾回绕。"""
        keys = self._registry.store.pending_keys(self._after, self._batch_size)
        loop = asyncio.get_running_loop()
        for key in keys:
            self._after = key
            due, delay = self._retry.get(key, (0.0, 0))
            if key in self._foreground or loop.time() < due:
                continue
            try:
                intent = self._registry.store.load_pending(key)
                if intent is None or await self.confirm(intent) is not None:
                    self._retry.pop(key, None)
                    continue
            except SubjectError as exc:
                report(key, exc.code)
            # 对明确未见提交和暂时故障都降频。只保留有限调度信息，事实仍在主库。
            delay = min(max(2, delay * 2), 300)
            if key not in self._retry and len(self._retry) >= 4096:
                del self._retry[next(iter(self._retry))]
            self._retry[key] = loop.time() + delay, delay
        if len(keys) < self._batch_size:
            self._after = None
