"""质检顾问通过 Kernel 绑定使用共享模型网关的线格式、错误与治理测试。"""

from __future__ import annotations

from typing import Any

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord
from ghrah_quality.ports import AdvisorExecutionError, AdvisorInvocation, AdvisorRequest
from ghrah_quality.runtime.bootstrap import QualityRuntimeConfig
from ghrah_quality.runtime.model_gateway import KernelAdvisorGateway


class FakeCaller:
    """记录动作并返回预置回执或异常的受授权 Caller。"""

    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, Any]] = []
        self.opened: list[tuple[str, list[str] | None]] = []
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


def request() -> AdvisorRequest:
    return AdvisorRequest(
        client_request_key="quality-advisor-key-1",
        purpose="quality.skill.review.v1",
        inspection_id="insp-1",
        system_prompt="只输出结构化审阅意见。",
        user_content='{"members":[]}',
        response_schema={"type": "object", "required": ["summary"]},
        max_output_tokens=600,
        timeout_seconds=30,
    )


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


def test_gateway_binding_is_validated() -> None:
    config = QualityRuntimeConfig.from_mapping(
        {"quality_db": "C:/quality.sqlite3", "model_gateway_binding": "/model/gateway"}
    )
    assert config.model_gateway_binding == "/model/gateway"
    with pytest.raises(ValueError, match="Kernel Caller"):
        KernelAdvisorGateway(None, path="/model/gateway")
    with pytest.raises(ValueError, match="Kernel"):
        KernelAdvisorGateway(FakeCaller(), path="model/gateway")


@pytest.mark.asyncio
async def test_submit_encodes_managed_request_and_returns_in_flight_view() -> None:
    caller = FakeCaller({"submit": view()})
    gateway = KernelAdvisorGateway(caller, path="/model/gateway")
    result = await gateway.submit(request())
    assert result == AdvisorInvocation(invocation_id="minv_1", status="queued")
    assert caller.opened == [("/model/gateway", ["submit"])]
    assert caller.closed == ["handle-1"]
    action, arguments = caller.calls[0]
    assert action == "submit"
    assert arguments == {
        "client_request_key": "quality-advisor-key-1",
        "purpose": "quality.skill.review.v1",
        "messages": [
            {"role": "system", "content": "只输出结构化审阅意见。"},
            {"role": "user", "content": '{"members":[]}'},
        ],
        "response_format": {
            "kind": "json_schema",
            "name": "quality_advisor_v1",
            "schema": {"type": "object", "required": ["summary"]},
        },
        "limits": {"timeout_seconds": 30, "max_output_tokens": 600},
    }


@pytest.mark.asyncio
async def test_terminal_views_keep_only_valid_model_output() -> None:
    caller = FakeCaller(
        {
            "submit": view(
                status="succeeded",
                output_text='{"summary":"可读"}',
                usage={"model": "managed-a", "input_tokens": 12, "output_tokens": 8},
            )
        }
    )
    gateway = KernelAdvisorGateway(caller, path="/model/gateway")
    succeeded = await gateway.submit(request())
    assert succeeded.status == "succeeded"
    assert succeeded.output_text == '{"summary":"可读"}'
    assert succeeded.model == "managed-a"
    assert succeeded.usage == {"model": "managed-a", "input_tokens": 12, "output_tokens": 8}
    assert succeeded.error_code is None

    caller.responses["get"] = view(
        status="failed",
        output_text="不得泄露的迟到文本",
        error={"code": "MODEL_BUDGET_EXCEEDED", "message": "预算耗尽"},
    )
    failed = await gateway.get("minv_1")
    assert failed.output_text is None
    assert failed.error_code == "MODEL_BUDGET_EXCEEDED"
    caller.responses["get"] = view(status="cancelled", output_text="迟到")
    cancelled = await gateway.get("minv_1")
    assert cancelled.output_text is None and cancelled.error_code == "MODEL_CANCELLED"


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
async def test_malformed_submit_views_fail_without_fake_success(bad: Any) -> None:
    caller = FakeCaller({"submit": bad})
    gateway = KernelAdvisorGateway(caller, path="/model/gateway")
    with pytest.raises(AdvisorExecutionError) as error:
        await gateway.submit(request())
    assert error.value.code == "MODEL_FAILED"
    assert caller.closed == ["handle-1"]


@pytest.mark.asyncio
async def test_get_checks_invocation_identity_and_lookup_handles_absence() -> None:
    caller = FakeCaller({"lookup": None, "get": view(invocation_id="minv_other")})
    gateway = KernelAdvisorGateway(caller, path="/model/gateway")
    assert await gateway.lookup("quality-advisor-key-1") is None
    with pytest.raises(AdvisorExecutionError) as error:
        await gateway.get("minv_1")
    assert error.value.code == "MODEL_FAILED"

    caller.responses["lookup"] = view(status="running")
    found = await gateway.lookup("quality-advisor-key-1")
    assert found is not None and found.status == "running"


@pytest.mark.asyncio
async def test_transport_faults_are_classified_without_claiming_success() -> None:
    caller = FakeCaller(
        {"lookup": RemoteError(ErrorRecord("WAIT_TIMEOUT", "暂不可达")), "get": TimeoutError()}
    )
    gateway = KernelAdvisorGateway(caller, path="/model/gateway")
    with pytest.raises(AdvisorExecutionError) as unknown:
        await gateway.lookup("quality-advisor-key-1")
    assert unknown.value.code == "UNKNOWN"
    assert (await gateway.get("minv_1")).status == "running"

    caller.responses["submit"] = RemoteError(ErrorRecord("NOT_FOUND", "不存在"))
    with pytest.raises(AdvisorExecutionError) as denied:
        await gateway.submit(request())
    assert denied.value.code == "MODEL_FAILED"
    assert caller.closed == ["handle-1", "handle-1", "handle-1"]


@pytest.mark.asyncio
async def test_missing_handle_and_cancel_are_explicit() -> None:
    class NoHandle(FakeCaller):
        async def open_receipt(
            self, path: str, *, actions: list[str] | None = None
        ) -> dict[str, Any]:
            del path, actions
            return {}

    gateway = KernelAdvisorGateway(NoHandle(), path="/model/gateway")
    with pytest.raises(AdvisorExecutionError) as error:
        await gateway.lookup("key")
    assert error.value.code == "MODEL_UNAVAILABLE"

    caller = FakeCaller({"cancel": {"cancel_requested": True}})
    await KernelAdvisorGateway(caller, path="/model/gateway").cancel("minv_1")
    assert caller.calls == [("cancel", {"invocation_id": "minv_1"})]
