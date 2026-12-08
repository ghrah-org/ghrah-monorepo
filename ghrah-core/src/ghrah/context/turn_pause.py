# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""运行中的暂停信号和可重建轮次检查点。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from ghrah.context.persistence.changes import ContextChanges
from ghrah.context.turn import TurnRevokedError

if TYPE_CHECKING:
    from ghrah.context.manager import ContextManager

PauseMode = Literal["soft", "hard"]


@dataclass(frozen=True)
class PauseCheckpoint:
    """恢复同一轮次所需的原分支位置与循环状态。"""

    node_id: str
    branch_id: str
    iteration: int
    max_iterations: int
    accumulated_data: dict[str, Any]
    emergency_halvings: int
    finish_response: bool = False
    max_iterations_hook_pending: bool = False
    closing_ability: str | None = None


class HardPauseRequestedError(Exception):
    """当前工作被要求立即退出，持久收尾由父执行完成。"""


class TurnPausedError(TurnRevokedError):
    """暂停已经原子提交，旧领取不再有写入权。"""


@dataclass
class TurnPauseControl:
    """单个领取的进程内信号，暂停请求和检查点以持久记录为准。"""

    manager: ContextManager
    turn_id: str
    attempt: int
    commit: Callable[[PauseCheckpoint, ContextChanges | None], Awaitable[None]]
    mode: PauseMode | None = None
    task: asyncio.Future[Any] | None = None
    tool_results: list[dict[str, Any]] = field(default_factory=list)

    def request(self, mode: PauseMode) -> None:
        """软终止可以升级，且只取消当前在途子任务一次。"""
        if self.mode == "hard":
            return
        self.mode = mode
        if mode == "hard" and self.task is not None:
            self.task.cancel()

    async def run[T](self, operation: Awaitable[T]) -> T:
        """隔离在途调用与负责事务收尾的 Runner 操作。"""
        task = asyncio.ensure_future(operation)
        self.task = task
        if self.mode == "hard":
            task.cancel()
        try:
            result = await task
            if self.mode == "hard":
                raise HardPauseRequestedError
            return result
        except asyncio.CancelledError:
            parent = asyncio.current_task()
            if self.mode == "hard" and parent is not None and not parent.cancelling():
                raise HardPauseRequestedError from None
            raise
        finally:
            self.task = None


current_pause: ContextVar[TurnPauseControl | None] = ContextVar("ghrah_turn_pause", default=None)


def pause_for(manager: ContextManager) -> TurnPauseControl | None:
    """只向拥有该领取的上下文暴露暂停信号。"""
    control = current_pause.get()
    return control if control is not None and control.manager is manager else None
