"""应用服务依赖的时钟、标识、快照与模型端口。"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .domain.models import SnapshotView, SubjectRef


class Clock(Protocol):
    """提供带时区的当前时间。"""

    def now(self) -> datetime:
        """返回当前 UTC 时间。"""


class IdStore(Protocol):
    """为检查、报告和事件生成稳定格式的标识。"""

    def new_id(self) -> str:
        """返回一个新的 UUIDv7 字符串。"""


class SnapshotError(Exception):
    """读取不可变快照失败；retryable 表示依赖暂时不可达。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class SnapshotReader(Protocol):
    """Core 只读能力快照端口。"""

    def open(self, subject: SubjectRef) -> SnapshotView | Awaitable[SnapshotView]:
        """按精确引用打开快照；同步或异步实现均不得退回到最新可变对象。"""


@dataclass(frozen=True, slots=True)
class AdvisorRequest:
    """一次只读文本顾问调用；模型只拿到脱敏材料与固定输出约束。"""

    client_request_key: str
    purpose: str
    inspection_id: str
    system_prompt: str
    user_content: str
    response_schema: dict[str, Any]
    max_output_tokens: int
    timeout_seconds: int


@dataclass(frozen=True, slots=True)
class AdvisorInvocation:
    """平台模型网关返回的调用视图；只有 succeeded 才携带原始 output_text。"""

    invocation_id: str
    status: str
    output_text: str | None = None
    model: str | None = None
    usage: dict[str, Any] | None = None
    error_code: str | None = None


class AdvisorExecutionError(Exception):
    """受管模型网关调用失败；code 使用平台稳定错误码。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        model_call_id: str | None = None,
        model: str | None = None,
        usage: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.model_call_id = model_call_id
        self.model = model
        self.usage = usage


class AdvisorGateway(Protocol):
    """平台受管模型网关端口：异步、幂等、可查回；质检仍自行校验输出。"""

    async def submit(self, request: AdvisorRequest) -> AdvisorInvocation:
        """以 client_request_key 幂等提交；返回 queued/running 或终态视图。"""

    async def lookup(self, client_request_key: str) -> AdvisorInvocation | None:
        """按提交键查回已受理的调用，用于提交应答丢失后的恢复。"""

    async def get(self, invocation_id: str) -> AdvisorInvocation:
        """读取一次调用状态；只有 succeeded 才允许出现 output_text。"""

    async def cancel(self, invocation_id: str) -> None:
        """尽最大努力请求取消，最终状态仍以 get 为准。"""


class UnavailableAdvisorGateway:
    """未装配真实模型网关时的显式失败端口，绝不伪造顾问通过。"""

    async def submit(self, request: AdvisorRequest) -> AdvisorInvocation:
        """报告模型不可用，由业务层生成无结论报告。"""
        del request
        raise AdvisorExecutionError("MODEL_UNAVAILABLE", "受管文本顾问网关尚未装配")

    async def lookup(self, client_request_key: str) -> AdvisorInvocation | None:
        """未装配时没有可查回的调用。"""
        del client_request_key
        return None

    async def get(self, invocation_id: str) -> AdvisorInvocation:
        """未装配时不存在可轮询的调用。"""
        del invocation_id
        raise AdvisorExecutionError("MODEL_UNAVAILABLE", "受管文本顾问网关尚未装配")

    async def cancel(self, invocation_id: str) -> None:
        """未装配时无可取消的远端调用。"""
        del invocation_id


class SystemClock:
    """生产环境 UTC 时钟。"""

    def now(self) -> datetime:
        """返回当前 UTC 时间。"""
        return datetime.now(UTC)


class Uuid7Store:
    """RFC 9562 UUIDv7 生成器；同毫秒内用随机 74 位保持足够分散。"""

    def new_id(self) -> str:
        """生成带毫秒时间前缀的 UUIDv7。"""
        milliseconds = time.time_ns() // 1_000_000
        randomness = int.from_bytes(os.urandom(10), "big")
        value = ((milliseconds & ((1 << 48) - 1)) << 80) | (0x7 << 76)
        value |= ((randomness >> 62) & 0xFFF) << 64
        value |= (0b10 << 62) | (randomness & ((1 << 62) - 1))
        return str(uuid.UUID(int=value))
