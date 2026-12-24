"""共享网关 Provider、幂等受理、串行执行与稳定视图的集成契约。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import (
    ResourceNamespace,
    ServiceAccessRule,
    StaticIdentityConfig,
    Subject,
)
from ghrah_kernel.provider import ProviderFault, ProviderResult
from ghrah_model_gateway.models import ModelRequest, ModelResult, TransportError
from ghrah_model_gateway.runtime import GatewayRuntimeConfig, build_runtime


class ScriptedTransport:
    """记录实际传输调用并按序返回终态或稳定技术失败。"""

    def __init__(self, outcomes: list[ModelResult | Exception]) -> None:
        self.outcomes = outcomes
        self.calls: list[tuple[str, ModelRequest]] = []

    async def complete(self, request: ModelRequest, *, invocation_id: str) -> ModelResult:
        self.calls.append((invocation_id, request))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def payload(**changes: Any) -> dict[str, Any]:
    """返回符合共享 wire 的受管调用参数。"""
    result: dict[str, Any] = {
        "client_request_key": "evolution:propose:run-1",
        "purpose": "evolution.propose.v1",
        "messages": [
            {"role": "system", "content": "只返回符合 schema 的 JSON"},
            {"role": "user", "content": '{"protocol":"ghrah.evolution-propose/v1"}'},
        ],
        "response_format": {
            "kind": "json_schema",
            "name": "evolution_proposals_v1",
            "schema": {"type": "object", "properties": {"proposals": {"type": "array"}}},
        },
        "limits": {"timeout_seconds": 180, "max_output_tokens": 4500},
    }
    result.update(changes)
    return result


def runtime_at(tmp_path: Path, *outcomes: ModelResult | Exception) -> tuple[Any, ScriptedTransport]:
    """建立独立临时网关，不依赖真实网络或宿主要素。"""
    transport = ScriptedTransport(list(outcomes))
    worker = SimpleNamespace(
        endpoint=object(),
        caller=None,
        enrollment="enroll-1",
        configuration={
            "data_dir": str(tmp_path),
            "allowed_purposes": ["evolution.propose.v1", "quality.skill.review.v1"],
            "poll_ms": 25,
        },
    )
    return build_runtime(worker, transport=transport), transport


def call(runtime: Any, action: str, arguments: Any) -> ProviderResult:
    """运行真实 Provider handler 并返回结果或让 ProviderFault 传播。"""
    result = runtime.provider.invoke_handler(SimpleNamespace(principal="worker"), action, arguments)
    return asyncio.run(result)


def test_provider_open_issues_grant_limited_to_caller_and_actions(tmp_path: Path) -> None:
    quality = Subject("ghrah", "quality", "service")
    identities = StaticIdentityConfig(
        (quality,),
        (),
        (ResourceNamespace("system", quality.ref),),
        (),
        GrantLifetime("instance"),
        (
            ServiceAccessRule(
                "quality-gateway",
                "system",
                "model-gateway",
                ("submit", "get", "cancel"),
                subject=quality.ref,
            ),
        ),
    )
    worker = SimpleNamespace(
        endpoint=object(),
        caller=None,
        enrollment="enroll-1",
        configuration={
            "data_dir": str(tmp_path),
            "allowed_purposes": ["quality.skill.review.v1"],
            "service_id": "model-gateway",
            "identities": identities.to_dict(),
        },
    )
    runtime = build_runtime(worker, transport=ScriptedTransport([]))
    runtime.provider.bound["gateway-scheme"] = {"name": "model-gateway"}
    opened = runtime.provider.open_handler(
        SimpleNamespace(scheme_id="gateway-scheme", principal=quality.ref), "/"
    )
    assert opened["actions"] == ["cancel", "get", "submit"]
    assert opened["grant"]["principal"] == quality.ref
    with pytest.raises(ProviderFault) as denied:
        runtime.provider.open_handler(
            SimpleNamespace(scheme_id="gateway-scheme", principal="unregistered"), "/"
        )
    assert denied.value.code == "ACCESS_DENIED"
    asyncio.run(runtime.close())


def test_config_and_database_resolution(tmp_path: Path) -> None:
    data = tmp_path / "data"
    raw = {
        "data_dir": str(data),
        "allowed_purposes": ["evolution.propose.v1"],
        "poll_ms": 33,
        "model_chat_completions_url": "https://model.example/v1/chat/completions",
        "model_name": "managed-chat",
        "model_api_key_env": "GATEWAY_MODEL_KEY",
    }
    config = GatewayRuntimeConfig.from_mapping(raw)
    assert config.db_path == (data / "model_gateway.sqlite3").resolve()
    assert config.poll_ms == 33 and config.poll_seconds == 0.033
    assert (
        GatewayRuntimeConfig.from_mapping({**raw, "gateway_db": "nested/gateway.sqlite"}).db_path
        == (data / "nested/gateway.sqlite").resolve()
    )
    for bad in (
        {},
        {"data_dir": str(data), "allowed_purposes": []},
        {"data_dir": str(data), "allowed_purposes": ["x", "x"]},
        {"data_dir": str(data), "allowed_purposes": [""]},
        {"data_dir": str(data), "allowed_purposes": ["x"], "poll_ms": 9},
        {"data_dir": str(data), "allowed_purposes": ["x"], "poll_ms": True},
        {
            "data_dir": str(data),
            "allowed_purposes": ["x"],
            "model_chat_completions_url": "https://x",
        },
        {"data_dir": str(data), "allowed_purposes": ["x"], "model_name": "m"},
        {"data_dir": str(data), "allowed_purposes": ["x"], "model_api_key_env": " "},
    ):
        with pytest.raises(ValueError):
            GatewayRuntimeConfig.from_mapping(bad)


def test_provider_submit_deduplicates_executes_and_maps_terminal_view(tmp_path: Path) -> None:
    runtime, transport = runtime_at(
        tmp_path,
        ModelResult(
            status="succeeded",
            output_text='{"proposals":[]}',
            model="managed-chat-a",
            usage={"input_tokens": 12, "output_tokens": 4},
        ),
    )
    assert runtime.config.db_path.exists()
    assert [name for name in runtime.provider.schemes[0]["actions"]] == [
        "submit",
        "get",
        "lookup",
        "cancel",
    ]
    opened = runtime.provider.open_handler(SimpleNamespace(principal="worker"), "/")
    assert opened["provider_object_id"] == "/" and opened["actions"] == [
        "submit",
        "get",
        "lookup",
        "cancel",
    ]
    with pytest.raises(ProviderFault) as missing:
        runtime.provider.open_handler(SimpleNamespace(principal="worker"), "/secret")
    assert missing.value.code == "NOT_FOUND"

    queued = call(runtime, "submit", payload())
    assert queued.reported_effect == "EFFECT_OCCURRED"
    invocation_id = queued.value["invocation_id"]
    assert invocation_id.startswith("minv_") and queued.value["status"] == "queued"
    duplicate = call(runtime, "submit", payload())
    assert duplicate.value == queued.value and transport.calls == []
    with pytest.raises(ProviderFault) as conflict:
        call(
            runtime,
            "submit",
            payload(
                client_request_key="evolution:propose:run-1", purpose="quality.skill.review.v1"
            ),
        )
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    assert asyncio.run(runtime.gateway.lookup("missing")) is None
    assert call(runtime, "lookup", {"client_request_key": "missing"}).value is None
    assert call(runtime, "get", {"invocation_id": invocation_id}).value == {
        "invocation_id": invocation_id,
        "status": "queued",
    }

    assert asyncio.run(runtime.gateway.execute_next()) is True
    assert len(transport.calls) == 1 and transport.calls[0][0] == invocation_id
    internal = transport.calls[0][1]
    assert internal.purpose == "evolution.propose.v1"
    assert internal.system_prompt == "只返回符合 schema 的 JSON"
    assert internal.user_content == '{"protocol":"ghrah.evolution-propose/v1"}'
    assert internal.response_schema == payload()["response_format"]["schema"]
    assert internal.timeout_seconds == 180 and internal.max_output_tokens == 4500
    done = call(runtime, "get", {"invocation_id": invocation_id})
    assert done.value == {
        "invocation_id": invocation_id,
        "status": "succeeded",
        "output_text": '{"proposals":[]}',
        "model": "managed-chat-a",
        "usage": {"input_tokens": 12, "output_tokens": 4},
    }
    assert (
        call(runtime, "lookup", {"client_request_key": "evolution:propose:run-1"}).value
        == done.value
    )
    assert asyncio.run(runtime.gateway.execute_next()) is False
    asyncio.run(runtime.close())


def test_provider_failures_are_bounded_and_cancelled_outputs_are_discarded(tmp_path: Path) -> None:
    runtime, transport = runtime_at(
        tmp_path,
        TransportError("MODEL_BUDGET_EXCEEDED", "预算或限流", retryable=True),
    )
    with pytest.raises(ProviderFault) as unsupported:
        call(runtime, "submit", payload(purpose="unapproved.purpose"))
    assert unsupported.value.code == "UNSUPPORTED_PURPOSE"
    with pytest.raises(ProviderFault) as invalid:
        call(runtime, "submit", payload(messages=[{"role": "user", "content": "hi"}]))
    assert invalid.value.code == "INVALID_REQUEST"
    for arguments in (
        {**payload(), "extra": 1},
        payload(response_format={"kind": "text", "name": "x", "schema": {}}),
        payload(limits={"timeout_seconds": 0, "max_output_tokens": 10}),
        payload(limits={"timeout_seconds": True, "max_output_tokens": 10}),
    ):
        with pytest.raises(ProviderFault) as malformed:
            call(runtime, "submit", arguments)
        assert malformed.value.code == "INVALID_REQUEST" and malformed.value.effect == "NO_EFFECT"
    with pytest.raises(ProviderFault) as unknown:
        call(runtime, "delete_everything", {})
    assert unknown.value.code == "UNKNOWN_ACTION"

    failed_id = call(runtime, "submit", payload()).value["invocation_id"]
    assert asyncio.run(runtime.gateway.execute_next()) is True
    failed = call(runtime, "get", {"invocation_id": failed_id}).value
    assert failed == {
        "invocation_id": failed_id,
        "status": "failed",
        "error": {"code": "MODEL_BUDGET_EXCEEDED", "message": "预算或限流", "retryable": True},
    }
    queued_id = call(runtime, "submit", payload(client_request_key="cancel-me")).value[
        "invocation_id"
    ]
    cancelled = call(runtime, "cancel", {"invocation_id": queued_id})
    assert cancelled.reported_effect == "EFFECT_OCCURRED" and cancelled.value["accepted"] is True
    assert call(runtime, "get", {"invocation_id": queued_id}).value["status"] == "cancelled"
    assert call(runtime, "cancel", {"invocation_id": queued_id}).reported_effect == "NO_EFFECT"
    assert len(transport.calls) == 1
    asyncio.run(runtime.close())


def test_gateway_requires_real_transport_configuration(tmp_path: Path) -> None:
    worker = SimpleNamespace(
        endpoint=object(),
        caller=None,
        enrollment="enroll-1",
        configuration={"data_dir": str(tmp_path), "allowed_purposes": ["evolution.propose.v1"]},
    )
    with pytest.raises(ValueError, match="模型传输器"):
        build_runtime(worker)
    with pytest.raises(ValueError, match="模型密钥环境变量"):
        build_runtime(
            worker,
            {
                **worker.configuration,
                "model_chat_completions_url": "https://model.example/v1/chat/completions",
                "model_name": "managed-chat",
                "model_api_key_env": "GATEWAY_RUNTIME_TEST_MISSING_KEY",
            },
        )
