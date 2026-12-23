"""经 Kernel 绑定访问平台共享模型网关的质检顾问适配器。

这里只做线格式转换和错误归一化；幂等键、超时和取消后的迟到结果处理仍由
AdvisorCoordinator 与网关各自负责。不读取模型端点、密钥或网关数据库。
"""

from __future__ import annotations

from typing import Any, Protocol

from ghrah_kernel.client import RemoteError

from ..ports import AdvisorExecutionError, AdvisorInvocation, AdvisorRequest

_TRANSIENT = frozenset(
    ("PROVIDER_UNAVAILABLE", "SERVICE_UNAVAILABLE", "HANDLE_NOT_FOUND", "BUSY", "WAIT_TIMEOUT")
)
_FAILURE_CODES = frozenset(
    (
        "MODEL_TIMEOUT",
        "MODEL_UNAVAILABLE",
        "MODEL_BUDGET_EXCEEDED",
        "MODEL_CANCELLED",
        "MODEL_FAILED",
    )
)
_STATUSES = frozenset(("queued", "running", "succeeded", "failed", "cancelled"))
_RESPONSE_NAME = "quality_advisor_v1"


class BoundCaller(Protocol):
    """Kernel Caller 中打开、调用、关闭受授权句柄的最小接口。"""

    async def open_receipt(self, path: str, *, actions: list[str] | None = None) -> dict[str, Any]:
        """打开资源并返回句柄与实例证据。"""
        ...

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        """在句柄上执行一次同步动作。"""
        ...

    async def close(self, handle: str) -> Any:
        """释放本次调用打开的句柄。"""
        ...


def _failure(code: str, message: str) -> AdvisorExecutionError:
    mapped = code if code in _FAILURE_CODES or code == "UNKNOWN" else "MODEL_FAILED"
    return AdvisorExecutionError(mapped, message)


def _parse_view(value: object, *, expected_id: str | None = None) -> AdvisorInvocation:
    """严格解析网关调用视图，任何畸形回执都按失败处理而非猜测成功。"""
    if not isinstance(value, dict):
        raise _failure("MODEL_FAILED", "模型网关返回的调用视图不是对象")
    invocation_id = value.get("invocation_id")
    status = value.get("status")
    if (
        not isinstance(invocation_id, str)
        or not invocation_id
        or len(invocation_id) > 256
        or status not in _STATUSES
    ):
        raise _failure("MODEL_FAILED", "模型网关返回了无效的调用标识或状态")
    if expected_id is not None and invocation_id != expected_id:
        raise _failure("MODEL_FAILED", "模型网关返回的调用标识与请求不一致")
    output = value.get("output_text")
    if status == "succeeded" and (not isinstance(output, str) or not output):
        raise _failure("MODEL_FAILED", "模型网关成功视图缺少模型输出")
    if status != "succeeded":
        output = None
    error = value.get("error")
    error_code = error.get("code") if isinstance(error, dict) else None
    if status == "failed":
        error_code = (
            error_code
            if isinstance(error_code, str) and error_code in _FAILURE_CODES
            else "MODEL_FAILED"
        )
    elif status == "cancelled":
        error_code = "MODEL_CANCELLED"
    else:
        error_code = None
    usage_value = value.get("usage")
    usage = dict(usage_value) if isinstance(usage_value, dict) else None
    model_value = value.get("model")
    if not isinstance(model_value, str) or not model_value:
        nested = usage.get("model") if usage is not None else None
        model_value = nested if isinstance(nested, str) and nested else None
    return AdvisorInvocation(
        invocation_id=invocation_id,
        status=status,
        output_text=output,
        model=model_value,
        usage=usage,
        error_code=error_code,
    )


class KernelAdvisorGateway:
    """把质检的 AdvisorGateway 端口映射到共享模型网关的 submit/get/lookup/cancel。"""

    def __init__(self, caller: BoundCaller | None, *, path: str):
        """绑定已授权的模型网关资源路径；未注入 Caller 时拒绝装配。"""
        if caller is None:
            raise ValueError("model_gateway_binding 需要可用的 Kernel Caller")
        if not isinstance(path, str) or not path.startswith("/") or path.strip() != path:
            raise ValueError("模型网关绑定必须是以 / 开头的 Kernel 资源路径")
        self._caller = caller
        self._path = path

    async def _invoke(self, action: str, arguments: dict[str, Any]) -> Any:
        try:
            receipt = await self._caller.open_receipt(self._path, actions=[action])
            handle = receipt.get("handle_id") if isinstance(receipt, dict) else None
            if not isinstance(handle, str) or not handle:
                raise _failure("MODEL_UNAVAILABLE", "模型网关绑定未返回有效句柄")
            try:
                return await self._caller.call(handle, action, arguments)
            finally:
                await self._caller.close(handle)
        except AdvisorExecutionError:
            raise
        except RemoteError as exc:
            code = "UNKNOWN" if exc.code in _TRANSIENT else exc.code
            raise _failure(code, str(exc)) from exc
        except (TimeoutError, ConnectionError, OSError) as exc:
            raise AdvisorExecutionError("UNKNOWN", "模型网关调用暂不可达") from exc

    @staticmethod
    def _wire_request(request: AdvisorRequest) -> dict[str, Any]:
        return {
            "client_request_key": request.client_request_key,
            "purpose": request.purpose,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_content},
            ],
            "response_format": {
                "kind": "json_schema",
                "name": _RESPONSE_NAME,
                "schema": request.response_schema,
            },
            "limits": {
                "timeout_seconds": request.timeout_seconds,
                "max_output_tokens": request.max_output_tokens,
            },
        }

    async def submit(self, request: AdvisorRequest) -> AdvisorInvocation:
        """以固定幂等键提交；返回原始调用视图供协调器持久化与归约。"""
        if not isinstance(request, AdvisorRequest):
            raise _failure("MODEL_FAILED", "顾问请求类型无效")
        value = await self._invoke("submit", self._wire_request(request))
        return _parse_view(value)

    async def lookup(self, client_request_key: str) -> AdvisorInvocation | None:
        """按同键查回调用；网关明确返回空时允许调用方重新提交同键。"""
        if not isinstance(client_request_key, str) or not client_request_key:
            raise _failure("MODEL_FAILED", "幂等键不能为空")
        value = await self._invoke("lookup", {"client_request_key": client_request_key})
        return None if value is None else _parse_view(value)

    async def get(self, invocation_id: str) -> AdvisorInvocation:
        """读取调用状态；瞬时传输错误按仍在途继续轮询，直至协调器期限。"""
        if not isinstance(invocation_id, str) or not invocation_id:
            raise _failure("MODEL_FAILED", "调用标识不能为空")
        try:
            value = await self._invoke("get", {"invocation_id": invocation_id})
        except AdvisorExecutionError as exc:
            if exc.code == "UNKNOWN":
                return AdvisorInvocation(invocation_id=invocation_id, status="running")
            raise
        return _parse_view(value, expected_id=invocation_id)

    async def cancel(self, invocation_id: str) -> None:
        """尽力请求网关取消；最终状态仍以随后 get 的网关事实为准。"""
        if not isinstance(invocation_id, str) or not invocation_id:
            raise _failure("MODEL_FAILED", "调用标识不能为空")
        await self._invoke("cancel", {"invocation_id": invocation_id})
