# SPDX-License-Identifier: Apache-2.0
"""一次原生启动对应一个图形会话。只处理受信适配器事实，不解析浏览器消息。"""

from dataclasses import dataclass, replace
from enum import Enum, auto
from uuid import uuid4

from .changes import Candidate, StaleTargetError


class Signal(Enum):
    """监督方按本次启动身份确认进程和显示源的变化，独立于窗口流。"""

    STARTED = auto()
    START_FAILED = auto()
    RESYNC = auto()
    DISPLAY_LOST = auto()
    EXITED = auto()


class Phase(Enum):
    """显示源丢失后仍需等待独立的进程退出确认。"""

    STARTING = auto()
    RUNNING = auto()
    DISPLAY_LOST = auto()


class Operation(Enum):
    """适配器按会话连续编号的窗口事实。"""

    MAP = auto()
    RENAME = auto()
    RAISE = auto()
    WITHDRAW = auto()


def _positive(value: int) -> bool:
    return type(value) is int and 0 < value < 2**53


@dataclass(frozen=True, slots=True)
class WindowEvent:
    """映射号使用建立事件的序号，原生窗口键只在适配器内部使用。"""

    seq: int
    op: Operation
    mapping: int
    title: str = ""

    def __post_init__(self) -> None:
        if not _positive(self.seq) or not _positive(self.mapping):
            raise ValueError("无效的窗口序号")
        if not isinstance(self.op, Operation) or not isinstance(self.title, str):
            raise ValueError("未知窗口操作或无效标题")
        if self.mapping > self.seq or (self.op is Operation.MAP) != (self.mapping == self.seq):
            raise ValueError("映射号必须来自该窗口的建立事件")
        if self.title and self.op not in (Operation.MAP, Operation.RENAME):
            raise ValueError("此操作不能修改窗口标题")


@dataclass(frozen=True, slots=True)
class Inventory:
    """截至指定序号仍存在的全部映射和标题。"""

    seq: int
    windows: tuple[tuple[int, str], ...]

    def __post_init__(self) -> None:
        if type(self.seq) is not int or not 0 <= self.seq < 2**53:
            raise ValueError("无效的清单水位")
        rows = tuple((key, title) for key, title in self.windows)
        for key, title in rows:
            if not _positive(key) or key > self.seq or not isinstance(title, str):
                raise ValueError("无效的清单映射")
        if len(dict(rows)) != len(rows):
            raise ValueError("清单重复声明映射")
        object.__setattr__(self, "windows", rows)


class RequestState(Enum):
    """请求只表达意图，超时后等待查询，拒绝后可重试。"""

    PENDING = auto()
    UNKNOWN = auto()
    REFUSED = auto()


@dataclass(frozen=True, slots=True)
class Request:
    """目标为实例时请求退出，目标为窗口时只请求关闭该映射。"""

    id: str
    target: str
    state: RequestState = RequestState.PENDING


@dataclass(frozen=True, slots=True)
class Reply:
    """拒绝和超时都不能作为窗口撤回或应用退出的依据。"""

    request: str
    state: RequestState


type NativeFact = Signal | WindowEvent | Inventory | Reply


@dataclass(frozen=True, slots=True)
class Mapping:
    """同一次映射存续期间，标题可变，Surface 身份不变。"""

    number: int
    surface: str
    title: str


@dataclass(frozen=True, slots=True)
class NativeSession:
    """实例引用同时标识唯一的一次启动，失去显示源后不能复用该会话。"""

    instance: str
    phase: Phase = Phase.STARTING
    seq: int = 0
    waiting_for: int | None = None
    last: WindowEvent | None = None
    windows: tuple[Mapping, ...] = ()
    requests: tuple[Request, ...] = ()

    def current(self, number: int, surface: str) -> bool:
        """只核验映射连续性。投递输入还须另行核验授权和视图就绪。"""
        return (
            self.phase is Phase.RUNNING
            and self.waiting_for is None
            and _positive(number)
            and any(w.number == number and w.surface == surface for w in self.windows)
        )

    def request(self, target: str) -> NativeSession:
        """按精确实例或当前窗口登记意图，防止重复投递。"""
        if target != self.instance and (
            self.waiting_for is not None or not any(w.surface == target for w in self.windows)
        ):
            raise StaleTargetError
        if any(r.target == target and r.state is not RequestState.REFUSED for r in self.requests):
            raise StaleTargetError
        others = tuple(r for r in self.requests if r.target != target)
        return replace(self, requests=(*others, Request(uuid4().hex, target)))

    def _reply(self, reply: Reply) -> NativeSession:
        request = next((r for r in self.requests if r.id == reply.request), None)
        if request is None or request.state is RequestState.REFUSED:
            raise StaleTargetError
        if reply.state not in (RequestState.UNKNOWN, RequestState.REFUSED):
            raise StaleTargetError
        return replace(
            self,
            requests=tuple(
                replace(r, state=reply.state) if r == request else r for r in self.requests
            ),
        )

    def observe(self, candidate: Candidate, fact: NativeFact) -> NativeSession | None:
        """与候选树同步推进。仅启动失败或进程确认退出时移除实例。"""
        if isinstance(fact, Reply):
            return self._reply(fact)
        if fact is Signal.EXITED or (fact is Signal.START_FAILED and self.phase is Phase.STARTING):
            candidate.exit({self.instance})
            return None
        if fact is Signal.STARTED and self.phase is Phase.STARTING:
            return replace(self, phase=Phase.RUNNING)
        if self.phase is not Phase.RUNNING:
            raise StaleTargetError
        if fact is Signal.RESYNC:
            # 控制通道恢复时可能没有后续增量，主动等待一次完整核对。
            return replace(self, waiting_for=self.waiting_for or self.seq)
        if fact is Signal.DISPLAY_LOST:
            cleared = self._sync(candidate, ())
            return replace(cleared, phase=Phase.DISPLAY_LOST, waiting_for=None, last=None)
        if isinstance(fact, Inventory):
            if self.waiting_for is None or fact.seq < self.waiting_for:
                raise StaleTargetError
            updated = self._sync(candidate, fact.windows)
            return replace(updated, seq=fact.seq, waiting_for=None, last=None)
        if isinstance(fact, WindowEvent):
            return self._event(candidate, fact)
        raise StaleTargetError

    def _event(self, candidate: Candidate, event: WindowEvent) -> NativeSession:
        if event.seq < self.seq or event == self.last:
            return self
        if event.seq == self.seq and self.last is None:
            # 经完整清单确认的水位已经覆盖了该事件。
            return self
        if self.waiting_for is not None or event.seq != self.seq + 1:
            return replace(self, waiting_for=max(self.waiting_for or 0, event.seq))

        titles = {w.number: w.title for w in self.windows}
        if event.op is not Operation.MAP and event.mapping not in titles:
            # 连续的事件却引用未知映射，不能再假设本地视图完整。
            return replace(self, waiting_for=event.seq)
        if event.op is Operation.WITHDRAW:
            del titles[event.mapping]
        elif event.op is not Operation.RAISE:
            titles[event.mapping] = event.title
        updated = self._sync(candidate, tuple(titles.items()))
        return replace(updated, seq=event.seq, last=event)

    def _sync(self, candidate: Candidate, rows: tuple[tuple[int, str], ...]) -> NativeSession:
        existing = {w.number: w for w in self.windows}
        if any(number <= self.seq and number not in existing for number, _ in rows):
            raise StaleTargetError
        windows = []
        for number, title in rows:
            previous = existing.pop(number, None)
            surface = previous.surface if previous else candidate.map_native(self.instance)
            windows.append(Mapping(number, surface, title))
        gone = {w.surface for w in existing.values()}
        candidate.withdraw(self.instance, gone)
        return replace(
            self,
            windows=tuple(windows),
            requests=tuple(r for r in self.requests if r.target not in gone),
        )
