"""经 Kernel 绑定使用平台共享模型网关的自进化适配器。

自进化只提交脱敏、有界的用途请求并读取调用事实；不读取厂商端点或密钥，
不把网关回执直接当作候选。输出解析、预算降级和迟到结果屏障仍由本模块负责。
"""

from __future__ import annotations

from typing import Any, Protocol

from ghrah_kernel.client import RemoteError

from .ports import ModelReceipt, ModelResult, PortUnavailable

_TRANSIENT = frozenset(
    ("PROVIDER_UNAVAILABLE", "SERVICE_UNAVAILABLE", "HANDLE_NOT_FOUND", "BUSY", "WAIT_TIMEOUT")
)
_STATUSES = frozenset(("queued", "running", "succeeded", "failed", "cancelled"))
_FAILURE_CODES = frozenset(
    (
        "MODEL_TIMEOUT",
        "MODEL_UNAVAILABLE",
        "MODEL_BUDGET_EXCEEDED",
        "MODEL_CANCELLED",
        "MODEL_FAILED",
    )
)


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


class KernelModelExecutor:
    """把 ModelExecutor 端口映射为模型网关的 submit/get/lookup/cancel 动作。"""

    def __init__(self, caller: BoundCaller | None, *, path: str):
        """绑定已授权资源路径；没有 Caller 或路径非法时拒绝装配。"""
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
                raise PortUnavailable(
                    "MODEL_UNAVAILABLE", "模型网关绑定未返回有效句柄", retryable=True
                )
            try:
                return await self._caller.call(handle, action, arguments)
            finally:
                await self._caller.close(handle)
        except PortUnavailable:
            raise
        except RemoteError as exc:
            code = (
                "MODEL_UNAVAILABLE"
                if exc.code in _TRANSIENT
                else exc.code
                if exc.code in _FAILURE_CODES
                else "MODEL_FAILED"
            )
            raise PortUnavailable(
                code, str(exc), retryable=code in ("MODEL_UNAVAILABLE", "MODEL_TIMEOUT")
            ) from exc
        except (TimeoutError, ConnectionError, OSError) as exc:
            raise PortUnavailable(
                "MODEL_UNAVAILABLE", "模型网关调用暂不可达", retryable=True
            ) from exc

    @staticmethod
    def _parse(value: object, *, expected_id: str | None = None) -> ModelResult:
        if not isinstance(value, dict):
            raise PortUnavailable("MODEL_FAILED", "模型网关返回的调用视图不是对象")
        invocation_id = value.get("invocation_id")
        status = value.get("status")
        if (
            not isinstance(invocation_id, str)
            or not invocation_id
            or len(invocation_id) > 256
            or status not in _STATUSES
        ):
            raise PortUnavailable("MODEL_FAILED", "模型网关返回了无效的调用标识或状态")
        if expected_id is not None and invocation_id != expected_id:
            raise PortUnavailable("MODEL_FAILED", "模型网关返回的调用标识与请求不一致")
        if status == "succeeded":
            output = value.get("output_text")
            if not isinstance(output, str) or not output:
                raise PortUnavailable("MODEL_FAILED", "模型网关成功视图缺少模型输出")
            return ModelResult(status="succeeded", output_text=output)
        if status in ("queued", "running"):
            return ModelResult(status=status)
        if status == "cancelled":
            return ModelResult(status="cancelled", error_code="MODEL_CANCELLED")
        error = value.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        return ModelResult(
            status="failed",
            error_code=code if isinstance(code, str) and code in _FAILURE_CODES else "MODEL_FAILED",
        )

    @staticmethod
    def _wire_request(request: object) -> dict[str, Any]:
        """把领域请求翻译为共享网关的公开 wire；领域内部字段不越过本适配器。"""
        keys = {
            "purpose",
            "system_prompt",
            "user_content",
            "response_schema",
            "max_output_tokens",
            "timeout_seconds",
        }
        if not isinstance(request, dict) or set(request) != keys:
            raise PortUnavailable("MODEL_FAILED", "模型调用请求不符合领域契约")
        purpose = request["purpose"]
        system_prompt = request["system_prompt"]
        user_content = request["user_content"]
        schema = request["response_schema"]
        output_tokens = request["max_output_tokens"]
        timeout_seconds = request["timeout_seconds"]
        if (
            not isinstance(purpose, str)
            or not purpose
            or not isinstance(system_prompt, str)
            or not system_prompt
            or not isinstance(user_content, str)
            or not user_content
            or not isinstance(schema, dict)
            or not isinstance(output_tokens, int)
            or isinstance(output_tokens, bool)
            or not isinstance(timeout_seconds, int)
            or isinstance(timeout_seconds, bool)
        ):
            raise PortUnavailable("MODEL_FAILED", "模型调用请求字段无效")
        return {
            "purpose": purpose,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "response_format": {
                "kind": "json_schema",
                "name": "evolution_proposals_v1",
                "schema": schema,
            },
            "limits": {
                "timeout_seconds": timeout_seconds,
                "max_output_tokens": output_tokens,
            },
        }

    async def submit(self, *, client_request_key: str, request: dict[str, Any]) -> ModelReceipt:
        """将脱敏领域请求规范化为受管异步提交，并检查受理回执。"""
        if not isinstance(client_request_key, str) or not client_request_key:
            raise PortUnavailable("MODEL_FAILED", "模型调用提交键不能为空")
        wire = self._wire_request(request)
        value = await self._invoke("submit", {"client_request_key": client_request_key, **wire})
        parsed = self._parse(value)
        assert isinstance(value, dict)
        return ModelReceipt(invocation_id=str(value["invocation_id"]), status=parsed.status)

    async def get(self, invocation_id: str) -> ModelResult:
        """读取指定调用的当前或终态事实，不把失败视图当作成功。"""
        if not isinstance(invocation_id, str) or not invocation_id:
            raise PortUnavailable("MODEL_FAILED", "模型调用标识不能为空")
        value = await self._invoke("get", {"invocation_id": invocation_id})
        return self._parse(value, expected_id=invocation_id)

    async def cancel(self, invocation_id: str) -> None:
        """尽力取消；最终状态以网关 get 的持久事实为准。"""
        if not isinstance(invocation_id, str) or not invocation_id:
            raise PortUnavailable("MODEL_FAILED", "模型调用标识不能为空")
        await self._invoke("cancel", {"invocation_id": invocation_id})

    async def lookup(self, client_request_key: str) -> ModelResult | None:
        """按同键查回调用；不存在返回 None，由调用方复用同键提交。"""
        if not isinstance(client_request_key, str) or not client_request_key:
            raise PortUnavailable("MODEL_FAILED", "模型调用提交键不能为空")
        value = await self._invoke("lookup", {"client_request_key": client_request_key})
        return None if value is None else self._parse(value)
