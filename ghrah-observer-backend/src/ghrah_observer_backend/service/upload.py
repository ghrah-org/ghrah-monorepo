# SPDX-License-Identifier: Apache-2.0
"""一个上传只绑定一个发布。各阶段单独结算，补偿仅可清理暂存。"""

import base64
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

from ..entity.gateway import CallOutcome, ForwardError, UploadRoute, UploadStage

STEP_MS = 1_500
FINISH_MS = 300_000
type Call = Callable[[str, dict[str, str], int], Awaitable[CallOutcome]]


async def transfer(
    begin: str,
    config: UploadRoute,
    arguments: dict[str, str],
    blocks: AsyncIterator[bytes],
    live: Callable[[], bool],
    call: Call,
) -> CallOutcome:
    """逐块复核发布资格。失败时保留出错阶段的证据，永不重发完成动作。"""
    stage: UploadStage = "begin"
    temporary = "NOT_DISPATCHED"
    session: dict[str, str] | None = None
    try:
        if not live():
            raise ForwardError("ROUTE_UNAVAILABLE", temporary)
        start = await call(begin, arguments, STEP_MS)
        temporary = start.effect
        token = start.value.get("upload_id") if isinstance(start.value, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise ForwardError("PROVIDER_UNAVAILABLE", temporary)
        session = {"upload_id": token}
        stage = "append"
        total = 0
        async for block in blocks:
            total += len(block)
            if total > config.max_bytes:
                raise ForwardError("TOO_LARGE", temporary)
            if not live():
                raise ForwardError("ROUTE_UNAVAILABLE", temporary)
            result = await call(
                config.append, {**session, "data": base64.b64encode(block).decode("ascii")}, STEP_MS
            )
            if temporary == "PROVIDER_REPORTED_NO_EFFECT":
                temporary = result.effect
        if not total:
            raise ForwardError("INVALID_PACKAGE", temporary)
        stage = "finish"
        if not live():
            raise ForwardError("ROUTE_UNAVAILABLE", "NOT_DISPATCHED")
        result = await call(config.finish, session, FINISH_MS)
        session = None
        return result
    except ForwardError as exc:
        # 本地流错误不能抹掉已知的暂存效果。完成是否生效只按完成回执判断。
        effect = temporary if stage == "append" and exc.effect == "NOT_DISPATCHED" else exc.effect
        raise ForwardError(exc.code, effect, exc.message, stage=stage) from exc
    finally:
        if session is not None:
            # abort 必须只释放原临时会话。即便路由已换代也绝不重新寻址。
            try:
                await call(config.abort, session, STEP_MS)
            except (ForwardError, OSError) as exc:
                logging.getLogger(__name__).warning(
                    "上传暂存清理失败 action=%s stage=%s reason=%s",
                    config.abort,
                    stage,
                    exc.code if isinstance(exc, ForwardError) else type(exc).__name__,
                )
