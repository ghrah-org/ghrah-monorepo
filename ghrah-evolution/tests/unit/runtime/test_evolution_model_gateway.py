"""自进化经 Kernel 绑定使用平台模型网关的线格式、回执与失败测试。"""

from __future__ import annotations

from typing import Any

import pytest
from ghrah_evolution.model_gateway import KernelModelExecutor
from ghrah_evolution.ports import ModelReceipt, ModelResult, PortUnavailable
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord


class FakeCaller:
    """记录模型网关动作并返回预置视图或异常。"""

    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses = responses or {}
        self.opened: list[tuple[str, list[str] | None]] = []
        self.calls: list[tuple[str, Any]] = []
        self.closed: list[str] = []

    async def open_receipt(self, path: str, *, actions: list[str] | None = None) -> dict[str, Any]:
        self.opened.append((path, actions))
        return {"handle_id": "handle-1"}

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        assert handle == "handle-1"
        self.calls.append((action, arguments))
        value = self.responses.get(action)
        if isinstance(value, Exception):
            raise value
        return value

    async def close(self, handle: str) -> None:
        self.closed.append(handle)


def view(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "invocation_id": "minv_1",
        "status": "queued",
        "model": None,
        "usage": None,
        "error": None,
    }
    value.update(overrides)
    return value


def test_model_binding_is_validated() -> None:
    gateway = KernelModelExecutor(FakeCaller(), path="/model/gateway")
    assert gateway is not None
    with pytest.raises(ValueError, match="Kernel Caller"):
        KernelModelExecutor(None, path="/model/gateway")
    with pytest.raises(ValueError, match="Kernel"):
        KernelModelExecutor(FakeCaller(), path="model/gateway")


@pytest.mark.asyncio
async def test_submit_get_lookup_and_cancel_map_managed_wire_actions() -> None:
    caller = FakeCaller({"submit": view(), "get": view(status="running"), "lookup": None})
    gateway = KernelModelExecutor(caller, path="/model/gateway")
    request = {
        "purpose": "evolution.propose.v1",
        "system_prompt": "只返回 JSON",
        "user_content": "{}",
        "response_schema": {"type": "object"},
        "max_output_tokens": 4500,
        "timeout_seconds": 180,
    }
    receipt = await gateway.submit(client_request_key="evolution-key-1", request=request)
    assert receipt == ModelReceipt(invocation_id="minv_1", status="queued")
    assert await gateway.get("minv_1") == ModelResult(status="running")
    assert await gateway.lookup("evolution-key-1") is None
    await gateway.cancel("minv_1")
    assert caller.opened == [
        ("/model/gateway", ["submit"]),
        ("/model/gateway", ["get"]),
        ("/model/gateway", ["lookup"]),
        ("/model/gateway", ["cancel"]),
    ]
    assert caller.closed == ["handle-1"] * 4
    assert caller.calls[0] == (
        "submit",
        {
            "client_request_key": "evolution-key-1",
            "purpose": "evolution.propose.v1",
            "messages": [
                {"role": "system", "content": "只返回 JSON"},
                {"role": "user", "content": "{}"},
            ],
            "response_format": {
                "kind": "json_schema",
                "name": "evolution_proposals_v1",
                "schema": {"type": "object"},
            },
            "limits": {"timeout_seconds": 180, "max_output_tokens": 4500},
        },
    )
    assert caller.calls[1:] == [
        ("get", {"invocation_id": "minv_1"}),
        ("lookup", {"client_request_key": "evolution-key-1"}),
        ("cancel", {"invocation_id": "minv_1"}),
    ]


@pytest.mark.asyncio
async def test_terminal_views_never_expose_late_output_on_failure() -> None:
    caller = FakeCaller(
        {
            "get": view(
                status="failed",
                output_text="迟到的不可信文本",
                error={"code": "MODEL_BUDGET_EXCEEDED", "message": "预算耗尽"},
            )
        }
    )
    gateway = KernelModelExecutor(caller, path="/model/gateway")
    failed = await gateway.get("minv_1")
    assert failed == ModelResult(status="failed", error_code="MODEL_BUDGET_EXCEEDED")
    caller.responses["get"] = view(status="cancelled", output_text="迟到")
    assert await gateway.get("minv_1") == ModelResult(
        status="cancelled", error_code="MODEL_CANCELLED"
    )
    caller.responses["get"] = view(status="succeeded", output_text='{"proposals":[]}')
    assert await gateway.get("minv_1") == ModelResult(
        status="succeeded", output_text='{"proposals":[]}'
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {"invocation_id": "", "status": "queued"},
        {"invocation_id": "minv_1", "status": "mystery"},
        {"invocation_id": "minv_1", "status": "succeeded"},
        {"invocation_id": "minv_1", "status": "succeeded", "output_text": ""},
    ],
)
@pytest.mark.asyncio
async def test_malformed_views_fail_without_fake_success(bad: Any) -> None:
    caller = FakeCaller({"get": bad})
    gateway = KernelModelExecutor(caller, path="/model/gateway")
    with pytest.raises(PortUnavailable) as error:
        await gateway.get("minv_1")
    assert error.value.code == "MODEL_FAILED"
    assert caller.closed == ["handle-1"]


@pytest.mark.asyncio
async def test_identity_mismatch_and_transport_faults_are_explicit() -> None:
    caller = FakeCaller({"get": view(invocation_id="minv_other")})
    gateway = KernelModelExecutor(caller, path="/model/gateway")
    with pytest.raises(PortUnavailable) as mismatch:
        await gateway.get("minv_1")
    assert mismatch.value.code == "MODEL_FAILED"
    caller.responses["lookup"] = RemoteError(ErrorRecord("WAIT_TIMEOUT", "暂不可达"))
    with pytest.raises(PortUnavailable) as transient:
        await gateway.lookup("evolution-key-1")
    assert transient.value.code == "MODEL_UNAVAILABLE" and transient.value.retryable is True
    caller.responses["get"] = TimeoutError()
    with pytest.raises(PortUnavailable) as timeout:
        await gateway.get("minv_1")
    assert timeout.value.code == "MODEL_UNAVAILABLE" and timeout.value.retryable is True
    caller.responses["cancel"] = RemoteError(ErrorRecord("MODEL_CANCELLED", "已取消"))
    with pytest.raises(PortUnavailable) as cancelled:
        await gateway.cancel("minv_1")
    assert cancelled.value.code == "MODEL_CANCELLED" and cancelled.value.retryable is False


@pytest.mark.asyncio
async def test_invalid_arguments_and_missing_handle_are_rejected() -> None:
    class NoHandle(FakeCaller):
        async def open_receipt(
            self, path: str, *, actions: list[str] | None = None
        ) -> dict[str, Any]:
            del path, actions
            return {}

    gateway = KernelModelExecutor(FakeCaller(), path="/model/gateway")
    for call in (
        lambda: gateway.submit(client_request_key="", request={"purpose": "x"}),
        lambda: gateway.submit(client_request_key="k", request={}),
        lambda: gateway.get(""),
        lambda: gateway.lookup(""),
        lambda: gateway.cancel(""),
    ):
        with pytest.raises(PortUnavailable) as invalid:
            await call()
        assert invalid.value.code == "MODEL_FAILED"
    with pytest.raises(PortUnavailable) as missing:
        await KernelModelExecutor(NoHandle(), path="/model/gateway").lookup("k")
    assert missing.value.code == "MODEL_UNAVAILABLE"
