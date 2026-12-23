"""KernelQualityChecker 与自进化运行时绑定的单元测试。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ghrah_evolution.kernel_ports import KernelQualityChecker
from ghrah_evolution.model_gateway import KernelModelExecutor
from ghrah_evolution.ports import (
    PortUnavailable,
    QualityInspection,
    UnavailableBaselineReader,
    UnavailableCandidatePublisher,
    UnavailableCandidateStager,
    UnavailableEvidenceReader,
    UnavailableModelExecutor,
    UnavailableQualityChecker,
)
from ghrah_evolution.runtime import EvolutionRuntimeConfig, build_runtime
from ghrah_evolution.worker import RuntimePorts
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord

DIGEST = "sha256:" + "a" * 64


class FakeCaller:
    """记录 Kernel 调用并返回预设动作结果的最小 Caller。"""

    def __init__(self, outcomes: dict[str, Any]):
        self.outcomes = outcomes
        self.opened: list[tuple[str, list[str] | None]] = []
        self.calls: list[tuple[str, str, Any]] = []
        self.closed: list[str] = []

    async def open_receipt(self, path: str, *, actions: list[str] | None = None) -> dict[str, Any]:
        self.opened.append((path, actions))
        return {"handle_id": "handle-1", "domain_id": "domain-1"}

    async def close(self, handle: str) -> dict[str, Any]:
        self.closed.append(handle)
        return {}

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        self.calls.append((handle, action, arguments))
        outcome = self.outcomes[action]
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(arguments)
        return deepcopy(outcome)


def _submit_ok(arguments: Any) -> dict[str, Any]:
    return {"inspection_id": "insp-1", "status": "queued", "created": True}


def _checker(outcomes: dict[str, Any]) -> tuple[KernelQualityChecker, FakeCaller]:
    caller = FakeCaller(outcomes)
    return KernelQualityChecker(caller, path="/quality"), caller


def _report() -> dict[str, Any]:
    return {"report_id": "report-1", "verdict": "pass", "deterministic": {"findings": []}}


def test_submit_uses_stable_wire_contract_and_returns_pending() -> None:
    """提交把自进化幂等键、受检引用与策略传给 quality，并释放句柄。"""
    checker, caller = _checker({"inspection_submit": _submit_ok})
    subject = {"kind": "ability_candidate", "id": "cand-1", "digest": DIGEST}
    result = asyncio.run(
        checker.submit(submit_key="submit:abc12345", subject=subject, policy_id="structure.v1")
    )
    assert result == QualityInspection(inspection_id="insp-1", status="pending")
    assert caller.opened == [("/quality", ["inspection_submit"])]
    assert caller.calls == [
        (
            "handle-1",
            "inspection_submit",
            {"idempotency_key": "submit:abc12345", "subject": subject, "policy_id": "structure.v1"},
        )
    ]
    assert caller.closed == ["handle-1"]


@pytest.mark.parametrize(
    ("status", "verdict", "expected"),
    [
        ("queued", None, "pending"),
        ("running", None, "pending"),
        ("cancelled", None, "cancelled"),
    ],
)
def test_get_maps_nonterminal_and_cancelled_views(
    status: str, verdict: str | None, expected: str
) -> None:
    """queued/running 归并为 pending，取消状态不被误认为完成。"""
    checker, _ = _checker(
        {"inspection_get": {"inspection_id": "insp-1", "status": status, "verdict": verdict}}
    )
    result = asyncio.run(checker.get("insp-1"))
    assert result.inspection_id == "insp-1"
    assert result.status == expected
    assert result.report is None


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [("pass", "passed"), ("reject", "rejected"), ("inconclusive", "inconclusive")],
)
def test_get_maps_succeeded_verdict_with_report(verdict: str, expected: str) -> None:
    """quality 的 succeeded + verdict 映射为自进化评估驱动可消费的结论。"""
    report = {**_report(), "verdict": verdict}
    checker, _ = _checker(
        {
            "inspection_get": {
                "inspection_id": "insp-1",
                "status": "succeeded",
                "verdict": verdict,
                "report": report,
            }
        }
    )
    result = asyncio.run(checker.get("insp-1"))
    assert result.status == expected
    assert result.report == report
    assert result.error_code is None


def test_get_maps_failed_error_and_nonretryable_remote_error() -> None:
    """持久化失败保留错误码；确定性协议拒绝不伪装成可重试 pending。"""
    checker, _ = _checker(
        {
            "inspection_get": {
                "inspection_id": "insp-1",
                "status": "failed",
                "error": {"code": "INTERNAL_ERROR", "message": "质检内部处理失败"},
            }
        }
    )
    failed = asyncio.run(checker.get("insp-1"))
    assert (failed.status, failed.error_code, failed.error_message) == (
        "failed",
        "INTERNAL_ERROR",
        "质检内部处理失败",
    )
    checker, _ = _checker({"inspection_get": RemoteError(ErrorRecord("NOT_FOUND", "检查不存在"))})
    rejected = asyncio.run(checker.get("insp-1"))
    assert rejected.status == "failed"
    assert rejected.error_code == "NOT_FOUND"
    assert rejected.error_message == "检查不存在"


def test_get_keeps_transient_remote_failure_retryable() -> None:
    """忙碌或暂时不可达时由评估驱动保留 pending。"""
    for code in ("BUSY", "PROVIDER_UNAVAILABLE", "WAIT_TIMEOUT"):
        checker, _ = _checker({"inspection_get": RemoteError(ErrorRecord(code, "质检暂不可达"))})
        with pytest.raises(PortUnavailable) as captured:
            asyncio.run(checker.get("insp-1"))
        assert captured.value.code == code
        assert captured.value.retryable is True


@pytest.mark.parametrize(
    "view",
    [
        None,
        {},
        {"inspection_id": "other", "status": "succeeded", "verdict": "pass", "report": {}},
        {"inspection_id": "insp-1", "status": "succeeded", "verdict": "pass"},
        {"inspection_id": "insp-1", "status": "succeeded", "verdict": "maybe", "report": {}},
        {"inspection_id": "insp-1", "status": "surprising"},
    ],
)
def test_malformed_get_view_fails_explicitly(view: object) -> None:
    """缺报告、错标识或未知状态不能被误报为通过或永久挂起。"""
    checker, _ = _checker({"inspection_get": view})
    result = asyncio.run(checker.get("insp-1"))
    assert result.status == "failed"
    assert result.error_code == "QUALITY_PROTOCOL_INVALID"


@pytest.mark.parametrize("outcome", [None, {}, {"inspection_id": "insp-1", "status": "weird"}])
def test_malformed_submit_receipt_fails_explicitly(outcome: object) -> None:
    """提交回执无效时返回失败评估，不抛出未分类异常。"""
    checker, _ = _checker({"inspection_submit": outcome})
    result = asyncio.run(
        checker.submit(
            submit_key="submit:abc12345",
            subject={"kind": "ability_candidate", "id": "cand-1", "digest": DIGEST},
            policy_id="structure.v1",
        )
    )
    assert result.status == "failed"
    assert result.error_code == "QUALITY_PROTOCOL_INVALID"


def test_cancel_reads_revision_then_submits_stable_idempotency_key() -> None:
    """取消以读取到的最新 revision 做 CAS，不直接写质检数据库。"""
    checker, caller = _checker(
        {
            "inspection_get": {"inspection_id": "insp-1", "status": "running", "revision": 3},
            "inspection_cancel": _submit_ok,
        }
    )
    asyncio.run(checker.cancel("insp-1"))
    assert [action for _handle, action, _args in caller.calls] == [
        "inspection_get",
        "inspection_cancel",
    ]
    assert caller.calls[1][2] == {
        "inspection_id": "insp-1",
        "expected_revision": 3,
        "idempotency_key": "evolution-cancel-insp-1-3",
    }
    assert caller.closed == ["handle-1", "handle-1"]


def test_cancel_terminal_inspection_is_noop() -> None:
    """已终态检查不产生取消调用，也不触碰其报告。"""
    checker, caller = _checker(
        {"inspection_get": {"inspection_id": "insp-1", "status": "succeeded"}}
    )
    asyncio.run(checker.cancel("insp-1"))
    assert [action for _handle, action, _args in caller.calls] == ["inspection_get"]


def test_submit_network_failure_is_reported_as_unavailable() -> None:
    """超时或连接失败转换为显式可重试不可用，不伪造检查结果。"""
    checker, _ = _checker({"inspection_submit": TimeoutError("wait timeout")})
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(
            checker.submit(
                submit_key="submit:abc12345",
                subject={"kind": "ability_candidate", "id": "cand-1", "digest": DIGEST},
                policy_id="structure.v1",
            )
        )
    assert captured.value.retryable is True


def test_runtime_validates_and_wires_quality_binding(tmp_path: Path) -> None:
    """配置 quality_binding 时装配真实调用适配器，显式 ports 或未绑定保持原语义。"""
    base = {"data_dir": str(tmp_path / "data")}
    assert EvolutionRuntimeConfig.from_mapping(base).quality_binding is None
    configured = EvolutionRuntimeConfig.from_mapping({**base, "quality_binding": "/quality"})
    assert configured.quality_binding == "/quality"
    for invalid in ("", "quality", "/quality ", " /quality", 42):
        with pytest.raises(ValueError):
            EvolutionRuntimeConfig.from_mapping({**base, "quality_binding": invalid})
    caller = FakeCaller({})
    kernel_worker = SimpleNamespace(
        endpoint=object(), caller=caller, enrollment="enroll-1", configuration=base
    )
    wired = build_runtime(kernel_worker, {**base, "quality_binding": "/quality"})
    assert isinstance(wired.worker.ports.quality, KernelQualityChecker)
    for invalid in ("", "model", "/model ", " /model", 42):
        with pytest.raises(ValueError):
            EvolutionRuntimeConfig.from_mapping({**base, "model_gateway_binding": invalid})
    configured_model = EvolutionRuntimeConfig.from_mapping(
        {**base, "model_gateway_binding": "/model/gateway"}
    )
    assert configured_model.model_gateway_binding == "/model/gateway"
    model_wired = build_runtime(kernel_worker, {**base, "model_gateway_binding": "/model/gateway"})
    assert isinstance(model_wired.worker.ports.model, KernelModelExecutor)
    assert isinstance(model_wired.worker.ports.quality, UnavailableQualityChecker)
    explicit_ports = RuntimePorts(
        evidence=UnavailableEvidenceReader(),
        baseline=UnavailableBaselineReader(),
        stager=UnavailableCandidateStager(),
        quality=UnavailableQualityChecker(),
        model=UnavailableModelExecutor(),
        publisher=UnavailableCandidatePublisher(),
    )
    overridden = build_runtime(
        kernel_worker, {**base, "quality_binding": "/quality"}, ports=explicit_ports
    )
    assert overridden.worker.ports is explicit_ports
    unwired = build_runtime(kernel_worker, base)
    assert isinstance(unwired.worker.ports.quality, UnavailableQualityChecker)
    callerless = SimpleNamespace(
        endpoint=object(), caller=None, enrollment="enroll-1", configuration=base
    )
    with pytest.raises(ValueError, match="Kernel Caller"):
        build_runtime(callerless, {**base, "quality_binding": "/quality"})
    with pytest.raises(ValueError, match="Kernel Caller"):
        build_runtime(callerless, {**base, "model_gateway_binding": "/model/gateway"})
