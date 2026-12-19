"""管理创建查证与临时上传清理的宿主任务。"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from ..entity.common import SubjectError
from ..service.project_agents.recovery import CreationRecovery
from ..service.room_attachments.commands import RoomAttachmentCommands

_LOG = logging.getLogger(__name__)


def _report(key: str, code: str) -> None:
    safe = key if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{32}", key) else "invalid"
    _LOG.warning("创建查证未完成 core_request_id=%s code=%s", safe, code)


async def _poll(recovery: CreationRecovery) -> None:
    delay = 1
    while True:
        try:
            await recovery.scan(_report)
            delay = 1
        except SubjectError as exc:
            _LOG.warning("创建查证队列读取失败 code=%s", exc.code)
            delay = min(delay * 2, 60)
        await asyncio.sleep(delay)


@asynccontextmanager
async def recover_creations(
    tasks: asyncio.TaskGroup, recovery: CreationRecovery | None
) -> AsyncIterator[None]:
    """先取消轮询并等待句柄归还，随后宿主才退出数据库与 Kernel 上下文。"""
    task = tasks.create_task(_poll(recovery), name="agent-creation-recovery") if recovery else None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def expire_uploads(uploads: RoomAttachmentCommands) -> None:
    """闲置期间也释放过期临时流。命令自身按单调时钟即时拒绝过期令牌。"""
    while True:
        await asyncio.sleep(30)
        uploads.expire()
