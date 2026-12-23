"""模型网关的请求、传输结果与对外调用视图。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """经规范化的一次短异步模型调用；调用方不携带厂商地址或密钥。"""

    purpose: str
    system_prompt: str
    user_content: str
    response_schema: dict[str, Any] | None = None
    max_output_tokens: int = 1024
    timeout_seconds: int = 120

    def __post_init__(self) -> None:
        """拒绝空用途、空材料及越界预算，避免把配置错误推迟到供应商请求。"""
        if not self.purpose or len(self.purpose) > 120:
            raise ValueError("purpose 必须为 1–120 个字符")
        if not self.system_prompt or not self.user_content:
            raise ValueError("系统提示与用户材料均不能为空")
        if not 1 <= self.max_output_tokens <= 32768:
            raise ValueError("max_output_tokens 超出允许范围")
        if not 1 <= self.timeout_seconds <= 600:
            raise ValueError("timeout_seconds 超出允许范围")

    def to_dict(self) -> dict[str, Any]:
        """转换为可持久化和跨进程传输的纯 JSON 对象。"""
        return {
            "purpose": self.purpose,
            "system_prompt": self.system_prompt,
            "user_content": self.user_content,
            "response_schema": self.response_schema,
            "max_output_tokens": self.max_output_tokens,
            "timeout_seconds": self.timeout_seconds,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ModelRequest:
        """从规范对象恢复请求，并核对字段类型。"""
        allowed = {
            "purpose",
            "system_prompt",
            "user_content",
            "response_schema",
            "max_output_tokens",
            "timeout_seconds",
        }
        if set(raw) - allowed:
            raise ValueError("请求包含未声明字段")
        schema = raw.get("response_schema")
        if schema is not None and not isinstance(schema, dict):
            raise ValueError("response_schema 必须为对象或 null")
        purpose = raw.get("purpose")
        system_prompt = raw.get("system_prompt")
        user_content = raw.get("user_content")
        max_output_tokens = raw.get("max_output_tokens", 1024)
        timeout_seconds = raw.get("timeout_seconds", 120)
        if (
            not isinstance(purpose, str)
            or not isinstance(system_prompt, str)
            or not isinstance(user_content, str)
            or not isinstance(max_output_tokens, int)
            or isinstance(max_output_tokens, bool)
            or not isinstance(timeout_seconds, int)
            or isinstance(timeout_seconds, bool)
        ):
            raise ValueError("请求字段类型无效")
        return cls(
            purpose=purpose,
            system_prompt=system_prompt,
            user_content=user_content,
            response_schema=schema,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )


@dataclass(frozen=True, slots=True)
class ModelResult:
    """传输适配器返回的终态结果；失败时不得携带模型输出。"""

    status: str
    output_text: str | None = None
    model: str | None = None
    usage: dict[str, Any] | None = None


class TransportError(Exception):
    """供应商或传输层失败；错误码是平台稳定值，原始密钥信息不得放入消息。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        model: str | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        """保存稳定错误码和可选计费事实，不接纳厂商原始响应。"""
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.model = model
        self.usage = usage


@dataclass(frozen=True, slots=True)
class ModelInvocation:
    """一次受管调用的持久化只读视图。"""

    invocation_id: str
    client_request_key: str
    status: str
    purpose: str
    output_text: str | None = None
    model: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
    attempts: int = 0
    cancel_requested: bool = False
