"""受管生成垂直流程：检查点、轮询、约束输出、显式降级与协作式取消。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ghrah_evolution.ports import ModelReceipt, ModelResult, PortUnavailable
from ghrah_evolution.store.model_calls import read_model_call
from ghrah_evolution.store.store import EvolutionStore
from ghrah_evolution.worker import EvolutionWorker, RuntimePorts
from support import (
    FakeBaseline,
    FakeEvidence,
    FakePublisher,
    FakeQuality,
    FakeStager,
    FixedClock,
    FixedIds,
    evidence_items,
    submit_payload,
)

VALID_OUTPUT = json.dumps(
    {
        "proposals": [
            {
                "key": "clarify-reading",
                "diagnosis": "用户要求先阅读文件",
                "evidence_seqs": [2],
                "changes": [{"op": "append_guidance", "items": ["先阅读相关文件再回答"]}],
            }
        ]
    },
    ensure_ascii=False,
)


class FakeModel:
    """按脚本返回受理、轮询与失败状态的内存模型端口。"""

    def __init__(
        self,
        results: list[ModelResult] | None = None,
        *,
        submit_error: Exception | None = None,
        receipt_status: str = "queued",
    ) -> None:
        self.results = list(results or [])
        self.submit_error = submit_error
        self.receipt_status = receipt_status
        self.submits: list[dict[str, Any]] = []
        self.gets: list[str] = []
        self.cancels: list[str] = []

    async def submit(self, *, client_request_key: str, request: dict[str, Any]) -> ModelReceipt:
        """记录请求并返回受理回执或注入的技术失败。"""
        self.submits.append({"client_request_key": client_request_key, "request": request})
        if self.submit_error is not None:
            raise self.submit_error
        return ModelReceipt(invocation_id="model-invocation-001", status=self.receipt_status)

    async def get(self, invocation_id: str) -> ModelResult:
        """返回脚本中的下一状态；脚本耗尽后持续返回运行中。"""
        self.gets.append(invocation_id)
        if self.results:
            return self.results.pop(0)
        return ModelResult(status="running")

    async def cancel(self, invocation_id: str) -> None:
        """记录尽力取消目标。"""
        self.cancels.append(invocation_id)

    async def lookup(self, client_request_key: str) -> ModelResult | None:
        """测试不依赖按键找回，返回 None。"""
        del client_request_key
        return None


def make_assisted(
    tmp_path: Any, model: FakeModel
) -> tuple[EvolutionStore, Any, EvolutionWorker, FixedClock, RuntimePorts]:
    """装配带受管模型 fake 的真实 Worker、服务和 SQLite。"""
    from ghrah_evolution.service import EvolutionService

    clock = FixedClock()
    store = EvolutionStore(tmp_path / "evolution.db", clock=clock.now)
    service = EvolutionService(store, ids=FixedIds("svc"), clock=clock)
    ports = RuntimePorts(
        evidence=FakeEvidence(evidence_items()),
        baseline=FakeBaseline(),
        stager=FakeStager(),
        quality=FakeQuality(),
        model=model,
        publisher=FakePublisher(),
    )
    worker = EvolutionWorker(store, ports=ports, ids=FixedIds("wrk"), clock=clock)
    return store, service, worker, clock, ports


def start_assisted(service: Any) -> str:
    """提交一条固定目标与来源的 assisted.v1 运行。"""
    return service.dispatch("run_submit", submit_payload("submit-assisted-flow", "assisted.v1"))[
        "run_id"
    ]


def test_valid_model_output_becomes_candidate_with_model_lineage(tmp_path: Any) -> None:
    """模型成功输出经 schema 验证后生成 model.v1 候选，请求字段匹配真实网关协议。"""
    model = FakeModel(
        [ModelResult(status="queued"), ModelResult(status="succeeded", output_text=VALID_OUTPUT)]
    )
    store, service, worker, clock, _ = make_assisted(tmp_path, model)
    run_id = start_assisted(service)
    assert asyncio.run(worker.run_once()) is True
    call = read_model_call(store, run_id)
    assert call is not None and call["status"] == "submitted"
    assert len(model.gets) == 1 and len(model.submits) == 1
    request = model.submits[0]["request"]
    assert set(request) == {
        "purpose",
        "system_prompt",
        "user_content",
        "response_schema",
        "max_output_tokens",
        "timeout_seconds",
    }
    assert request["purpose"] == "evolution.propose.v1"
    assert model.submits[0]["client_request_key"] == "evolution:propose:" + run_id
    payload = json.loads(request["user_content"])
    assert payload["target"]["member"] == "skills/demo-skill/SKILL.md"
    assert [item["seq"] for item in payload["evidence"]] == [1, 2]
    clock.advance(seconds=1)
    assert asyncio.run(worker.drain()) >= 1
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed" and run["error"] is None
    assert run["generation"] == {
        "requested": "assisted.v1",
        "used": "model.v1",
        "degraded_reason": None,
        "model_call_id": "model-invocation-001",
    }
    assert run["evidence"]["modeled_seqs"] == [1, 2]
    assert run["units"][0]["payload"]["correction_seq"] == 2
    assert run["units"][0]["payload"]["correction_text"]
    assert len(run["candidates"]) == 1
    candidate = service.dispatch(
        "candidate_get", {"candidate_id": run["candidates"][0]["candidate_id"]}
    )
    assert candidate["generator"] == "model.v1"
    assert candidate["diagnosis"] == "用户要求先阅读文件"
    assert candidate["diagnosis_evidence"][0]["seq"] == 2
    assert "先阅读相关文件再回答" in candidate["diff"]["text"]
    finished = read_model_call(store, run_id)
    assert finished["status"] == "succeeded"
    assert json.loads(finished["output_json"]) == VALID_OUTPUT


def test_valid_empty_proposals_is_not_degraded(tmp_path: Any) -> None:
    """有效空提议不触发确定性降级，也不创建候选。"""
    model = FakeModel([ModelResult(status="succeeded", output_text='{"proposals":[]}')])
    store, service, worker, clock, _ = make_assisted(tmp_path, model)
    run_id = start_assisted(service)
    asyncio.run(worker.run_once())
    clock.advance(seconds=1)
    asyncio.run(worker.drain())
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed" and run["candidates"] == []
    assert run["generation"]["used"] == "model.v1"
    assert run["generation"]["degraded_reason"] is None
    assert "NO_CANDIDATES" in run["error_codes"]
    assert read_model_call(store, run_id)["status"] == "succeeded"


def test_invalid_model_output_degrades_and_never_becomes_candidates(tmp_path: Any) -> None:
    """坏 JSON 整份作废，调用显式 failed，降级基线产物标为 deterministic。"""
    model = FakeModel([ModelResult(status="succeeded", output_text="not-json")])
    store, service, worker, clock, _ = make_assisted(tmp_path, model)
    run_id = start_assisted(service)
    asyncio.run(worker.run_once())
    clock.advance(seconds=1)
    asyncio.run(worker.drain())
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed" and run["error"] is None
    assert run["generation"]["used"] == "deterministic.v1"
    assert run["generation"]["degraded_reason"] == "MODEL_OUTPUT_INVALID"
    assert "MODEL_OUTPUT_INVALID_FALLBACK" in run["error_codes"]
    assert len(run["candidates"]) == 1
    candidate = service.dispatch(
        "candidate_get", {"candidate_id": run["candidates"][0]["candidate_id"]}
    )
    assert candidate["generator"] == "deterministic.v1"
    finished = read_model_call(store, run_id)
    assert finished["status"] == "failed"
    assert json.loads(finished["error_json"])["code"] == "MODEL_OUTPUT_INVALID"
    assert json.loads(finished["output_json"]) == {"invalid_output": True}


def test_unavailable_model_degrades_on_submit_without_polling(tmp_path: Any) -> None:
    """模型端口不可用立即降级，检查点留下真实失败原因。"""
    model = FakeModel(submit_error=PortUnavailable("MODEL_UNAVAILABLE", "模型暂不可用"))
    store, service, worker, _, _ = make_assisted(tmp_path, model)
    run_id = start_assisted(service)
    asyncio.run(worker.drain())
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed"
    assert run["generation"]["degraded_reason"] == "MODEL_UNAVAILABLE"
    assert run["generation"]["used"] == "deterministic.v1"
    assert "MODEL_UNAVAILABLE_FALLBACK" in run["error_codes"]
    assert model.gets == []
    call = read_model_call(store, run_id)
    assert call["status"] == "failed"
    assert json.loads(call["error_json"])["code"] == "MODEL_UNAVAILABLE"


def test_timeout_degrades_after_cancelling_remote_invocation(tmp_path: Any) -> None:
    """轮询超过策略时限即尽力取消远程调用并降级，不把在途当失败候选。"""
    model = FakeModel([ModelResult(status="queued"), ModelResult(status="running")])
    store, service, worker, clock, _ = make_assisted(tmp_path, model)
    run_id = start_assisted(service)
    asyncio.run(worker.run_once())
    clock.advance(seconds=1)
    asyncio.run(worker.run_once())
    assert model.gets == ["model-invocation-001", "model-invocation-001"]
    assert model.cancels == []
    clock.advance(seconds=180)
    asyncio.run(worker.drain())
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed"
    assert run["generation"]["degraded_reason"] == "MODEL_TIMEOUT"
    assert "MODEL_TIMEOUT_FALLBACK" in run["error_codes"]
    assert model.cancels == ["model-invocation-001"]
    call = read_model_call(store, run_id)
    assert call["status"] == "failed"
    assert json.loads(call["error_json"])["code"] == "MODEL_TIMEOUT"


def test_cancel_while_model_pending_cancels_remote_and_closes_checkpoint(tmp_path: Any) -> None:
    """排队期间用户取消：运行 cancelled，模型调用 cancelled，不生成候选。"""
    model = FakeModel()
    store, service, worker, _, _ = make_assisted(tmp_path, model)
    run_id = start_assisted(service)
    asyncio.run(worker.run_once())
    before = service.dispatch("run_get", {"run_id": run_id})
    service.dispatch(
        "run_cancel",
        {
            "run_id": run_id,
            "expected_revision": before["revision"],
            "idempotency_key": "cancel-assisted-0001",
        },
    )
    asyncio.run(worker.run_once())
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "cancelled"
    assert run["candidates"] == []
    assert model.cancels == ["model-invocation-001"]
    call = read_model_call(store, run_id)
    assert call["status"] == "cancelled"
    assert json.loads(call["error_json"])["code"] == "MODEL_CANCELLED"
