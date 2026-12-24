"""Kernel Provider 分发适配、错误映射与 bootstrap 配置测试（不联网、不起真实端点）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from ghrah_evolution.provider import (
    EVOLUTION_ACTIONS,
    NO_EFFECT_CODES,
    invoke_evolution,
    make_provider,
    open_evolution_resource,
)
from ghrah_evolution.runtime import EvolutionRuntimeConfig, build_runtime
from ghrah_evolution.service import EvolutionService
from ghrah_evolution.store.store import EvolutionStore
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import (
    ResourceNamespace,
    ServiceAccessRule,
    StaticIdentityConfig,
    Subject,
)
from ghrah_kernel.provider import ProviderFault, ProviderResult
from support import FixedClock, FixedIds, submit_payload


def test_provider_open_issues_grant_limited_by_principal_and_scheme(tmp_path: Any) -> None:
    observer = Subject("ghrah", "observer", "service")
    identities = StaticIdentityConfig(
        (observer,),
        (),
        (ResourceNamespace("system", observer.ref),),
        (),
        GrantLifetime("instance"),
        (
            ServiceAccessRule(
                "observer-evolution",
                "system",
                "evolution",
                ("run_list", "candidate_get"),
                subject=observer.ref,
            ),
        ),
    )
    raw = {
        "evolution_db": str(tmp_path / "evolution.db"),
        "service_id": "evolution",
        "identities": identities.to_dict(),
    }
    worker = SimpleNamespace(endpoint=object(), caller=None, enrollment="e", configuration=raw)
    runtime = build_runtime(worker)
    runtime.provider.bound["evolution-scheme"] = {"name": "evolution"}
    opened = runtime.provider.open_handler(
        SimpleNamespace(scheme_id="evolution-scheme", principal=observer.ref), "/"
    )
    assert opened["actions"] == ["candidate_get", "run_list"]
    assert opened["grant"]["principal"] == observer.ref
    with pytest.raises(ProviderFault) as denied:
        runtime.provider.open_handler(
            SimpleNamespace(scheme_id="evolution-scheme", principal="unregistered"), "/"
        )
    assert denied.value.code == "ACCESS_DENIED"


def _service(tmp_path: Any) -> EvolutionService:
    """建立仅含真实存储与确定性时钟的自进化服务。"""
    clock = FixedClock()
    store = EvolutionStore(tmp_path / "evolution.db", clock=clock.now)
    return EvolutionService(store, ids=FixedIds("svc"), clock=clock)


def _fault(code: str, effect: str, call: Any) -> ProviderFault:
    """断言调用抛出指定 Kernel ProviderFault 并核对效果证据。"""
    with pytest.raises(ProviderFault) as captured:
        call()
    assert captured.value.code == code
    assert captured.value.effect == effect
    return captured.value


def test_open_resource_lists_all_actions_and_rejects_unknown_path() -> None:
    """根资源只列出声明动作，其他路径显式 NOT_FOUND。"""
    for path in (None, "/"):
        opened = open_evolution_resource(path)
        assert opened["result"] == "opened"
        assert opened["provider_object_id"] == "/"
        assert opened["actions"] == list(EVOLUTION_ACTIONS)
    assert "candidate_publish" in EVOLUTION_ACTIONS
    assert len(set(EVOLUTION_ACTIONS)) == len(EVOLUTION_ACTIONS)
    _fault("NOT_FOUND", "NO_EFFECT", lambda: open_evolution_resource("/unknown"))


def test_invoke_evolution_success_effects_and_error_mapping(tmp_path: Any) -> None:
    """同步分发真实服务：读动作 NO_EFFECT、写动作 EFFECT_OCCURRED，领域错误映射为稳定码。"""
    service = _service(tmp_path)
    policies = invoke_evolution(service, "policy_list", {})
    assert policies.effect == "NO_EFFECT"
    ids = [item["id"] for item in policies.value["items"]]
    assert "deterministic.v1" in ids and "assisted.v1" in ids

    submitted = invoke_evolution(service, "run_submit", submit_payload(), principal="ui-1")
    assert submitted.effect == "EFFECT_OCCURRED"
    run_id = submitted.value["run_id"]
    assert submitted.value["created"] is True
    replay = invoke_evolution(service, "run_submit", submit_payload(), principal="ui-1")
    assert replay.effect == "EFFECT_OCCURRED"
    assert replay.value["run_id"] == submitted.value["run_id"]
    assert replay.value["created"] is False and submitted.value["created"] is True
    assert replay.value["status"] == "queued"

    fetched = invoke_evolution(service, "run_get", {"run_id": run_id})
    assert fetched.effect == "NO_EFFECT" and fetched.value["status"] == "queued"
    listed = invoke_evolution(service, "run_list", {"status": "queued"})
    assert listed.effect == "NO_EFFECT" and listed.value["items"][0]["run_id"] == run_id

    cancelled = invoke_evolution(
        service,
        "run_cancel",
        {"run_id": run_id, "expected_revision": 1, "idempotency_key": "cancel-provider-1"},
        principal="ui-1",
    )
    assert cancelled.effect == "EFFECT_OCCURRED"
    assert cancelled.value["status"] == "cancelled"

    _fault(
        "UNKNOWN_ACTION",
        "NO_EFFECT",
        lambda: invoke_evolution(service, "run_delete", {}),
    )
    _fault(
        "INVALID_ARGUMENT",
        "NO_EFFECT",
        lambda: invoke_evolution(service, "candidate_get", ["not", "an", "object"]),
    )
    _fault(
        "INVALID_ARGUMENT",
        "NO_EFFECT",
        lambda: invoke_evolution(service, "run_get", ["not", "an", "object"]),
    )
    _fault(
        "INVALID_ARGUMENT",
        "NO_EFFECT",
        lambda: invoke_evolution(service, "run_get", {"run_id": "x", "extra": 1}),
    )
    _fault(
        "RUN_NOT_FOUND",
        "NO_EFFECT",
        lambda: invoke_evolution(service, "run_get", {"run_id": "missing-run"}),
    )
    _fault(
        "RUN_NOT_FOUND",
        "NO_EFFECT",
        lambda: invoke_evolution(
            service,
            "run_cancel",
            {
                "run_id": "missing-run",
                "expected_revision": 1,
                "idempotency_key": "cancel-missing-1",
            },
        ),
    )
    _fault(
        "POLICY_NOT_FOUND",
        "NO_EFFECT",
        lambda: invoke_evolution(
            service, "run_submit", submit_payload(policy_id="not-a-policy"), principal="ui-1"
        ),
    )
    _fault(
        "CANDIDATE_NOT_FOUND",
        "NO_EFFECT",
        lambda: invoke_evolution(service, "candidate_get", {"candidate_id": "missing"}),
    )
    _fault(
        "CANDIDATE_NOT_FOUND",
        "NO_EFFECT",
        lambda: invoke_evolution(
            service,
            "candidate_approve",
            {
                "candidate_id": "missing",
                "expected_revision": 1,
                "expected_gate_digest": "sha256:" + "a" * 64,
                "idempotency_key": "approve-missing-1",
            },
            principal="reviewer-1",
        ),
    )
    _fault(
        "CANDIDATE_NOT_FOUND",
        "NO_EFFECT",
        lambda: invoke_evolution(
            service,
            "candidate_publish",
            {
                "candidate_id": "missing",
                "expected_revision": 1,
                "gate_digest": "sha256:" + "a" * 64,
                "review_id": "review-1",
                "idempotency_key": "publish-missing-1",
            },
            principal="reviewer-1",
        ),
    )
    assert "CANDIDATE_NOT_FOUND" in NO_EFFECT_CODES
    assert "DEPENDENCY_UNAVAILABLE" in NO_EFFECT_CODES
    assert "IDEMPOTENCY_CONFLICT" in NO_EFFECT_CODES


def test_make_provider_builds_kernel_handler_with_context_principal(tmp_path: Any) -> None:
    """make_provider 暴露声明方案，handler 返回 ProviderResult 并使用上下文 principal。"""
    service = _service(tmp_path)
    provider = make_provider(service, object(), "enrollment-1")
    assert provider.schemes == [
        {"name": "evolution", "contract": "ghrah.evolution/v1", "actions": list(EVOLUTION_ACTIONS)}
    ]
    opened = provider.open_handler(SimpleNamespace(principal="ui-1"), "/")
    assert opened["actions"] == list(EVOLUTION_ACTIONS)
    context = SimpleNamespace(principal="ui-1")
    result = _await_provider(provider, context, "run_submit", submit_payload())
    assert isinstance(result, ProviderResult)
    assert result.reported_effect == "EFFECT_OCCURRED" and result.value["created"] is True
    assert provider.schemes[0]["contract"] == "ghrah.evolution/v1"
    _fault(
        "UNKNOWN_ACTION",
        "NO_EFFECT",
        lambda: _await_provider(provider, context, "nope", {}),
    )


def _await_provider(provider: Any, context: Any, action: str, arguments: Any) -> ProviderResult:
    """运行 Kernel Provider 的异步 handler（同时兼容同步返回）。"""
    result = provider.invoke_handler(context, action, arguments)
    if asyncio.iscoroutine(result):
        return asyncio.run(result)
    return result


def test_runtime_config_resolves_database_and_validates_bounds(tmp_path: Any) -> None:
    """worker.configuration 的 evolution_db / data_dir / 轮询与分页配置按规则解析。"""
    data_dir = tmp_path / "data"
    absolute = tmp_path / "custom" / "evo.db"
    config = EvolutionRuntimeConfig.from_mapping({"evolution_db": str(absolute)})
    assert config.db_path == absolute.resolve()
    assert config.poll_ms == 200 and config.evidence_page_size == 200 and config.poll_seconds == 0.2

    relative = EvolutionRuntimeConfig.from_mapping(
        {
            "evolution_db": "nested/evo.sqlite",
            "data_dir": str(data_dir),
            "poll_ms": 50,
            "evidence_page_size": 10,
        }
    )
    assert relative.db_path == (data_dir / "nested" / "evo.sqlite").resolve()
    assert (
        relative.poll_ms == 50
        and relative.evidence_page_size == 10
        and relative.poll_seconds == 0.05
    )

    only_dir = EvolutionRuntimeConfig.from_mapping(
        {"data_dir": str(data_dir), "poll_ms": 10, "evidence_page_size": 1}
    )
    assert only_dir.db_path == (data_dir / "evolution.db").resolve()

    override = EvolutionRuntimeConfig.from_mapping(
        {"evolution_db": str(absolute), "data_dir": str(data_dir)}
    )
    assert override.db_path == absolute.resolve()

    for bad in (
        {},
        {"evolution_db": "   "},
        {"evolution_db": "relative.db"},
        {"evolution_db": "relative.db", "data_dir": ""},
        {"data_dir": 123},
        {"data_dir": str(data_dir), "poll_ms": 9},
        {"data_dir": str(data_dir), "poll_ms": 60001},
        {"data_dir": str(data_dir), "poll_ms": True},
        {"data_dir": str(data_dir), "poll_ms": "200"},
        {"data_dir": str(data_dir), "evidence_page_size": 0},
        {"data_dir": str(data_dir), "evidence_page_size": 501},
        {"data_dir": str(data_dir), "evidence_page_size": False},
        [],
        None,
    ):
        with pytest.raises(ValueError):
            EvolutionRuntimeConfig.from_mapping(bad)  # type: ignore[arg-type]


def test_build_runtime_wires_real_sqlite_provider_and_default_unavailable_ports(
    tmp_path: Any,
) -> None:
    """bootstrap 读取 worker.configuration，真实 SQLite 落盘；未接外部端口时显式失败。"""
    data_dir = tmp_path / "runtime-data"
    kernel_worker = SimpleNamespace(
        endpoint=object(),
        caller=None,
        enrollment="enroll-1",
        configuration={"data_dir": str(data_dir), "poll_ms": 25, "evidence_page_size": 7},
    )
    runtime = build_runtime(kernel_worker)
    assert runtime.config.db_path == (data_dir / "evolution.db").resolve()
    assert runtime.config.poll_ms == 25 and runtime.worker.evidence_page_size == 7
    assert runtime.store.path == runtime.config.db_path
    assert [scheme["name"] for scheme in runtime.provider.schemes] == ["evolution"]
    assert runtime.provider.schemes[0]["actions"] == list(EVOLUTION_ACTIONS)

    opened = runtime.provider.open_handler(SimpleNamespace(principal="ui-1"), "/")
    assert opened["actions"] == list(EVOLUTION_ACTIONS)
    context = SimpleNamespace(principal="ui-1")

    def _invoke(action: str, arguments: Any) -> ProviderResult:
        return _await_provider(runtime.provider, context, action, arguments)

    policies = _invoke("policy_list", {})
    assert isinstance(policies, ProviderResult)
    assert policies.reported_effect == "NO_EFFECT"
    assert {item["id"] for item in policies.value["items"]} >= {"deterministic.v1", "assisted.v1"}
    _fault("UNKNOWN_ACTION", "NO_EFFECT", lambda: _invoke("nope", {}))
    _fault("INVALID_ARGUMENT", "NO_EFFECT", lambda: _invoke("run_get", "not-object"))
    _fault("RUN_NOT_FOUND", "NO_EFFECT", lambda: _invoke("run_get", {"run_id": "missing"}))

    submitted = _invoke("run_submit", submit_payload())
    assert submitted.reported_effect == "EFFECT_OCCURRED"
    run_id = submitted.value["run_id"]
    assert runtime.worker.store is runtime.store
    assert asyncio.run(runtime.worker.run_once()) is True
    failed = _invoke("run_get", {"run_id": run_id})
    assert failed.reported_effect == "NO_EFFECT"
    assert failed.value["status"] == "failed"
    assert failed.value["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert failed.value["error"]["retryable"] is True
    assert failed.value["candidates"] == []
    assert runtime.config.db_path.exists()


def test_build_runtime_with_observer_publication_guards_publish_ui(tmp_path: Any) -> None:
    """声明 observer_publication 时追加 lifecycle 方案，但非管理员不得触发 UI 发布。"""
    kernel_worker = SimpleNamespace(
        endpoint=object(),
        caller=None,
        enrollment="enroll-1",
        configuration={
            "evolution_db": str(tmp_path / "evo.db"),
            "observer_publication": {"backend": "observer"},
            "administrator": "admin-1",
        },
    )
    runtime = build_runtime(kernel_worker)
    assert [scheme["name"] for scheme in runtime.provider.schemes] == ["evolution", "lifecycle"]
    assert runtime.provider.schemes[1]["actions"] == ["publish_ui"]

    def _publish(context: Any) -> ProviderResult:
        return _await_provider(runtime.provider, context, "publish_ui", {})

    _fault(
        "ACCESS_DENIED", "NO_EFFECT", lambda: _publish(SimpleNamespace(principal="someone-else"))
    )
    _fault("ACCESS_DENIED", "NO_EFFECT", lambda: _publish(SimpleNamespace()))


def test_build_runtime_explicit_config_overrides_worker_configuration(tmp_path: Any) -> None:
    """显式 raw_config 优先于 worker.configuration，并校验缺库配置失败。"""
    kernel_worker = SimpleNamespace(
        endpoint=object(),
        caller=None,
        enrollment="enroll-1",
        configuration={"data_dir": str(tmp_path / "ignored")},
    )
    explicit = build_runtime(
        kernel_worker,
        {"data_dir": str(tmp_path / "explicit")},
        clock=FixedClock(),
        ids=FixedIds("t"),
    )
    assert explicit.config.db_path == (tmp_path / "explicit" / "evolution.db").resolve()
    with pytest.raises(ValueError):
        build_runtime(kernel_worker, {})
    wrong_type: Any = SimpleNamespace(
        endpoint=object(), caller=None, enrollment="e", configuration=None
    )
    with pytest.raises(ValueError):
        build_runtime(wrong_type)


def test_no_effect_codes_are_stable_catalog() -> None:
    """效果映射目录覆盖所有显式拒绝类错误码并保持不可变。"""
    assert NO_EFFECT_CODES == frozenset(NO_EFFECT_CODES)
    for code in (
        "INVALID_ARGUMENT",
        "REVISION_CONFLICT",
        "ALREADY_TERMINAL",
        "NOT_ELIGIBLE",
        "REVIEW_REQUIRED",
        "PUBLICATION_EXISTS",
        "GATE_CHANGED",
    ):
        assert code in NO_EFFECT_CODES


def test_idempotency_conflict_maps_to_no_effect(tmp_path: Any) -> None:
    """同一幂等键不同请求的领域冲突映射为 ProviderFault(IDEMPOTENCY_CONFLICT, NO_EFFECT)。"""
    service = _service(tmp_path)
    invoke_evolution(service, "run_submit", submit_payload(), principal="ui-1")
    _fault(
        "IDEMPOTENCY_CONFLICT",
        "NO_EFFECT",
        lambda: invoke_evolution(
            service, "run_submit", submit_payload(policy_id="assisted.v1"), principal="ui-1"
        ),
    )
