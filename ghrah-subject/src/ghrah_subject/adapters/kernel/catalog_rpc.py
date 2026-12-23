"""统一远端目录的截止时间、错误翻译与引用释放。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient, closing_reference

from ...entity.common import CallContext, SubjectError


@dataclass(frozen=True, slots=True)
class CatalogSession:
    caller: KernelClient
    handle: str
    deadline: float | None

    async def read(self, action: str, arguments: dict) -> dict:
        """同一次目录读取的所有下游调用共用原截止时间。"""
        invocation = await self.caller.invoke(
            self.handle, action, arguments, deadline=self.deadline
        )
        async with closing_reference(self.caller, invocation):
            result = await self.caller.wait(invocation)
        if result.error and result.error.code in ("INVALID_ARGUMENT", "MIGRATION_REQUIRED"):
            raise SubjectError(result.error.code, "目录参数无效或需要迁移")
        if (
            result.error
            or result.delivery_status != "DELIVERED"
            or not isinstance(result.value, dict)
        ):
            raise SubjectError("PROVIDER_UNAVAILABLE", "远程目录暂不可用")
        return result.value


@asynccontextmanager
async def catalog_session(
    caller: KernelClient, target: str, actions: list[str], ctx: CallContext
) -> AsyncIterator[CatalogSession]:
    """读取、解码或等待失败均关闭外层引用，不回退到其他目录。"""
    try:
        if ctx.deadline is not None and ctx.deadline <= asyncio.get_running_loop().time():
            raise TimeoutError
        async with asyncio.timeout_at(ctx.deadline):
            handle = await caller.open(target, actions=actions)
            async with closing_reference(caller, handle):
                yield CatalogSession(caller, handle, ctx.deadline)
    except SubjectError:
        raise
    except (RemoteError, OSError, ValueError, TypeError, KeyError) as exc:
        raise SubjectError("PROVIDER_UNAVAILABLE", "远程目录暂不可用") from exc
