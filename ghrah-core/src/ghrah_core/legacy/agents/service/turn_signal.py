"""领取期间的精确在途调用取消。"""

import asyncio
from collections.abc import Coroutine
from typing import Any


class HardPauseError(Exception):
    """通知轮次推进者保存硬暂停检查点。"""


class TurnSignal:
    """硬暂停只取消该领取的在途调用，推进者继续负责保存检查点。"""

    def __init__(self) -> None:
        self._call: asyncio.Task[Any] | None = None
        self._hard = False

    def hard_pause(self) -> None:
        """标记硬暂停并取消本次领取当前的在途工作。"""
        if not self._hard:
            self._hard = True
            if self._call is not None:
                self._call.cancel()

    async def work[T](self, operation: Coroutine[Any, Any, T]) -> T:
        """让执行任务和可被精确取消的外部调用拥有不同生命周期。"""
        self._call = task = asyncio.create_task(operation)
        if self._hard:
            task.cancel()
        try:
            return await task
        except asyncio.CancelledError as exc:
            parent = asyncio.current_task()
            if self._hard and parent is not None and not parent.cancelling():
                raise HardPauseError from exc
            raise
        finally:
            self._call = None
