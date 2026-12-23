"""受管模型调用的持久化网关内核。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from .models import (
    ModelInvocation,
    ModelRequest,
    ModelResult,
    TransportError,
)
from .store import GatewayStore


class GatewayRequestError(Exception):
    """请求在受理前被拒绝；不创建调用记录，也不消耗模型预算。"""

    def __init__(self, code: str, message: str) -> None:
        """保存稳定拒绝码和可展示消息。"""
        super().__init__(message)
        self.code = code
        self.message = message


class ModelTransport(Protocol):
    """由平台部署绑定的实际模型执行器；业务模块看不到厂商密钥。"""

    async def complete(self, request: ModelRequest, *, invocation_id: str) -> ModelResult:
        """执行一次调用并返回稳定结果，原始厂商错误不得越过此边界。"""
        ...


class ManagedModelGateway:
    """持久化幂等受理、串行执行尝试与终态屏障的网关内核。"""

    def __init__(
        self,
        store: GatewayStore,
        transport: ModelTransport,
        *,
        allowed_purposes: frozenset[str],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """绑定自有存储、平台传输器、用途白名单与时钟。"""
        self.store = store
        self.transport = transport
        self.allowed_purposes = allowed_purposes
        self.clock = clock

    @staticmethod
    def _digest(request: ModelRequest) -> tuple[str, str]:
        raw = json.dumps(
            request.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def submit(self, client_request_key: str, request: ModelRequest) -> ModelInvocation:
        """按提交键幂等受理；同键异内容明确冲突，不覆盖已受理调用。"""
        if not isinstance(request, ModelRequest):
            raise GatewayRequestError("INVALID_REQUEST", "请求必须为规范模型调用对象")
        if (
            not isinstance(client_request_key, str)
            or not client_request_key
            or len(client_request_key) > 200
        ):
            raise GatewayRequestError("INVALID_REQUEST", "提交键必须为 1–200 个字符")
        if request.purpose not in self.allowed_purposes:
            raise GatewayRequestError("UNSUPPORTED_PURPOSE", "当前平台未允许该用途的受管调用")
        raw, digest = self._digest(request)
        existing = self.store.lookup(client_request_key)
        if existing is not None:
            stored = self.store.request_record(existing.invocation_id)
            if stored is None or stored[1] != digest:
                raise GatewayRequestError("IDEMPOTENCY_CONFLICT", "同一提交键对应了不同请求内容")
            return existing
        created, _inserted = self.store.insert(
            invocation_id=f"minv_{uuid4().hex}",
            client_request_key=client_request_key,
            purpose=request.purpose,
            request_json=raw,
            request_digest=digest,
            now=self.clock(),
        )
        return created

    async def get(self, invocation_id: str) -> ModelInvocation:
        """按调用标识读取当前状态；不存在时报告稳定 NOT_FOUND。"""
        found = self.store.get(invocation_id)
        if found is None:
            raise GatewayRequestError("NOT_FOUND", "模型调用不存在")
        return found

    async def lookup(self, client_request_key: str) -> ModelInvocation | None:
        """按提交键查回记录，供提交应答丢失后的调用方恢复。"""
        return self.store.lookup(client_request_key)

    async def cancel(self, invocation_id: str) -> bool:
        """取消尚未开始的调用，或阻止在途调用的迟到结果成为成功。"""
        return self.store.request_cancel(invocation_id, self.clock())

    async def execute_next(self) -> bool:
        """领取最早的排队调用并等待一次传输尝试，返回是否处理了任务。"""
        job = self.store.claim_next(self.clock())
        if job is None:
            return False
        record = self.store.request_record(job.invocation_id)
        if record is None:
            return True
        raw, _digest = record
        try:
            request = ModelRequest.from_dict(raw)
        except TypeError, ValueError:
            self.store.finish(
                job.invocation_id,
                status="failed",
                now=self.clock(),
                error_code="INVALID_REQUEST",
                error_message="持久化请求违反规范",
            )
            return True
        try:
            async with asyncio.timeout(request.timeout_seconds):
                result = await self.transport.complete(request, invocation_id=job.invocation_id)
            if not isinstance(result, ModelResult):
                raise TransportError("MODEL_FAILED", "模型传输返回了无效结果")
            if result.status == "succeeded":
                if not isinstance(result.output_text, str) or not result.output_text:
                    raise TransportError("MODEL_FAILED", "模型成功结果缺少文本")
                self.store.finish(
                    job.invocation_id,
                    status="succeeded",
                    now=self.clock(),
                    output_text=result.output_text,
                    model=result.model,
                    usage=result.usage or {},
                )
            elif result.status == "cancelled":
                self.store.finish(
                    job.invocation_id,
                    status="cancelled",
                    now=self.clock(),
                    model=result.model,
                    usage=result.usage or {},
                )
            else:
                self.store.finish(
                    job.invocation_id,
                    status="failed",
                    now=self.clock(),
                    error_code="MODEL_FAILED",
                    error_message="模型调用未成功完成",
                    model=result.model,
                    usage=result.usage or {},
                )
        except TimeoutError:
            self.store.finish(
                job.invocation_id,
                status="failed",
                now=self.clock(),
                error_code="MODEL_TIMEOUT",
                error_message="模型调用超过超时预算",
                retryable=True,
            )
        except TransportError as exc:
            self.store.finish(
                job.invocation_id,
                status="failed",
                now=self.clock(),
                error_code=exc.code,
                error_message=exc.message,
                retryable=exc.retryable,
                model=exc.model,
                usage=exc.usage,
            )
        except asyncio.CancelledError:
            self.store.finish(
                job.invocation_id,
                status="cancelled",
                now=self.clock(),
            )
            raise
        except Exception:
            self.store.finish(
                job.invocation_id,
                status="failed",
                now=self.clock(),
                error_code="MODEL_FAILED",
                error_message="模型调用发生未分类失败",
            )
        return True

    def recover_orphans(self) -> int:
        """启动恢复时标记未知在途结果，不自动重发以避免重复扣费。"""
        return self.store.recover_orphans(self.clock())
