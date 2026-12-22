"""单 Agent 文本应用服务。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from ghrah.legacy.chat.actor import (
    ActorAgent,
    ModelError,
)
from ghrah.legacy.chat.store import (
    ChatStore,
    open_store,
)
from ghrah.legacy.communication.submission import (
    Acceptance,
    Submission,
)


class Chat:
    """在 HTTP 和 IPC 请求之外消费同一个持久化队列。"""

    def __init__(self, actor: ActorAgent, store: ChatStore) -> None:
        self._actor = actor
        self._store = store
        self._wake = asyncio.Event()
        self.task = asyncio.create_task(self._dispatch())

    def append(self, submission: Submission) -> Acceptance:
        """确认一次持久受理，再唤醒独立调度任务。"""
        if self.task.done():
            self.task.result()
            raise RuntimeError("消息调度已经停止")
        accepted = self._store.accept(submission)
        self._wake.set()
        return accepted

    def list(self) -> dict:
        """从 Core 的权威数据库读取近期对话。"""
        return {"agent_name": self._actor.name, **self._store.recent()}

    def status(self) -> dict:
        """返回 Agent 当前的运行与排队状态。"""
        activity = self._store.activity()
        return {"state": "busy" if any(activity.values()) else "ready", **activity}

    async def _dispatch(self) -> None:
        while True:
            self._wake.clear()
            row = self._store.claim()
            if row is None:
                await self._wake.wait()
                continue
            turn = row["turn_id"]
            try:
                reply = await self._actor.receive(self._store.context(row["sequence"]), row["text"])
            except ModelError as exc:
                self._store.settle(turn, error=exc.code)
            else:
                self._store.settle(turn, reply=reply)

    async def aclose(self) -> None:
        """收束推理并标记被中断的轮次。"""
        self.task.cancel()
        try:
            await asyncio.gather(self.task, return_exceptions=True)
            await self._actor.aclose()
        finally:
            self._store.interrupt()


@asynccontextmanager
async def open_chat(actor: ActorAgent, database: Path) -> AsyncIterator[Chat]:
    """打开或恢复一个固定 Agent 的文本会话。"""
    with open_store(database) as store:
        chat = Chat(actor, store)
        try:
            yield chat
        finally:
            await chat.aclose()
