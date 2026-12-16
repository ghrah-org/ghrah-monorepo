# SPDX-License-Identifier: Apache-2.0
"""按精确发布绑定受信的图形适配器，每个实例拥有独立的请求通道。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from .display import Channel, Displays, Sink
from .native import NativeFact, NativeSession, Phase, Reply, RequestState, Signal
from .state import Snapshot


@dataclass(frozen=True, slots=True)
class Intent:
    """mapping 为空时请求退出进程，否则只请求关闭指定映射。"""

    request: str
    mapping: int | None


type Publish = Callable[[str, NativeFact], Awaitable[NativeSession | None]]


class NativePort:
    """适配器只能报告本次运行的事实，不能指定其他桌面或实例。"""

    def __init__(self, instance: str, publish: Publish, displays: Displays) -> None:
        self._instance = instance
        self._publish = publish
        self._changed = asyncio.Event()
        self._session: NativeSession | None = None
        self._sent: set[str] = set()
        self._displays = displays
        self._channels: dict[int, Channel] = {}
        self._sink: Sink | None = None

    def enable_display(self, sink: Sink) -> None:
        """适配器在报告首窗前登记本次会话的输入接收方。"""
        if self._sink is not None or self._channels:
            raise ValueError("不能替换已绑定的显示源")
        self._sink = sink

    def resize(self, mapping: int, width: int, height: int) -> None:
        """失效旧尺寸的在途输入，无需提交结构修订。"""
        if channel := self._channels.get(mapping):
            channel.resize(width, height)

    def frame(self, mapping: int, width: int, height: int, jpeg: bytes) -> None:
        """仅向仍有效的映射提交帧。"""
        if channel := self._channels.get(mapping):
            channel.publish(width, height, jpeg)

    def streams(self) -> dict[str, str]:
        """将当前可用的凭据关联到精确 Surface。"""
        if self._session is None:
            return {}
        return {
            w.surface: ch.token
            for w in self._session.windows
            if (ch := self._channels.get(w.number))
        }

    def _update(self, session: NativeSession | None) -> None:
        """按最新已提交状态唤醒接收方，撤回的请求不再投递。"""
        active = (
            {w.number for w in session.windows}
            if session and session.waiting_for is None
            else set()
        )
        for key in self._channels.keys() - active:
            self._displays.revoke(self._channels.pop(key))
        if self._sink is not None:
            for key in active - self._channels.keys():
                self._channels[key] = self._displays.open(key, self._sink)
        self._session = session
        self._changed.set()

    async def report(self, fact: NativeFact) -> NativeSession | None:
        """提交事实并检查返回会话的 waiting_for，以便在断序时补齐清单。"""
        return await self._publish(self._instance, fact)

    async def receive(self) -> Intent | None:
        """仅交付仍有效的待处理请求。会话结束时返回空。"""
        while self._session is not None:
            session = self._session
            self._sent.intersection_update(r.id for r in session.requests)
            for request in session.requests:
                if request.id in self._sent or request.state is not RequestState.PENDING:
                    continue
                mapping = None
                if request.target != self._instance:
                    if session.waiting_for is not None:
                        continue
                    mapping = next(w.number for w in session.windows if w.surface == request.target)
                self._sent.add(request.id)
                return Intent(request.id, mapping)
            self._changed.clear()
            await self._changed.wait()
        return None

    async def run(self, adapter: Adapter) -> None:
        """适配器返回或抛错均不证明进程退出，只有监督方可确认退出。"""
        try:
            await adapter(self)
        except Exception:
            logging.exception("原生图形适配器异常退出")
        session = self._session
        if session is None:
            return
        if session.phase is Phase.STARTING:
            await self.report(Signal.START_FAILED)
            return
        if session.phase is Phase.RUNNING:
            await self.report(Signal.DISPLAY_LOST)
        # 失联前可能已交付退出请求，不能使用户一直停留在等待确认状态。
        self._sent.clear()
        while intent := await self.receive():
            await self.report(Reply(intent.request, RequestState.UNKNOWN))


type Adapter = Callable[[NativePort], Awaitable[None]]
type Adapters = Mapping[str, Adapter]


class Bindings:
    """适配器任务跟随本连接存活，实例结束或发布撤回时释放。"""

    def __init__(
        self, adapters: Adapters, publish: Publish, tasks: asyncio.TaskGroup, displays: Displays
    ) -> None:
        self._adapters = adapters
        self._publish = publish
        self._tasks = tasks
        self._displays = displays
        self._running: dict[str, tuple[NativePort, asyncio.Task[None]]] = {}

    def sync(self, snapshot: Snapshot) -> None:
        """根据双树及会话快照启停适配器，不为重复通知再次启动。"""
        entries = {app.id: app.entry for app in snapshot.topology.instances}
        for key in tuple(self._running):
            if snapshot.session(key) is None:
                self._stop(key)
        for session in snapshot.sessions:
            key = session.instance
            if key not in self._running:
                port = NativePort(key, self._publish, self._displays)
                adapter = self._adapters[entries[key]]
                self._running[key] = port, self._tasks.create_task(port.run(adapter))
            self._running[key][0]._update(session)

    def streams(self) -> dict[str, str]:
        """只汇总本连接的活动显示通道。"""
        return {
            key: token
            for port, _ in self._running.values()
            for key, token in port.streams().items()
        }

    def _stop(self, key: str) -> None:
        port, task = self._running.pop(key)
        port._update(None)
        if task is not asyncio.current_task():
            task.cancel()

    def close(self) -> None:
        """连接关闭时停止本桌面所有适配器。"""
        for key in tuple(self._running):
            self._stop(key)
