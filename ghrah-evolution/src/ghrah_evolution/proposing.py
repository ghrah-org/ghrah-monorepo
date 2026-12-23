"""自进化生成阶段：确定性基线、说明性降级与受管模型检查点恢复。"""

from __future__ import annotations

import json
from typing import Any

from .assisted import AssistedExecution, _reason_from_code
from .domain.generate import generate_baseline
from .domain.model_request import ModelInputTooLarge, build_model_request
from .domain.models import EvolutionError, TargetRef
from .domain.policies import PolicySpec, get_policy
from .ports import BaselineReader, Clock, IdStore, ModelExecutor, PortUnavailable
from .store.model_calls import create_model_call, model_request, read_model_call
from .store.operations import (
    evidence_items_for,
    is_cancelled,
    loads,
    unit_rows,
)
from .store.progress import save_generation
from .store.store import EvolutionStore, RunCancelledError

_FALLBACK_WARNINGS = {
    "MODEL_UNAVAILABLE": "MODEL_UNAVAILABLE_FALLBACK",
    "MODEL_OUTPUT_INVALID": "MODEL_OUTPUT_INVALID_FALLBACK",
    "MODEL_TIMEOUT": "MODEL_TIMEOUT_FALLBACK",
    "MODEL_BUDGET_EXCEEDED": "MODEL_BUDGET_EXCEEDED_FALLBACK",
    "MODEL_FAILED": "MODEL_FAILED_FALLBACK",
    "MODEL_CANCELLED": "MODEL_CANCELLED_FALLBACK",
    "TARGET_TOO_LARGE_FOR_MODEL": "MODEL_INPUT_TOO_LARGE_FALLBACK",
}


class ProposingDriver(AssistedExecution):
    """推进确定性或受管生成阶段，一次只对当前运行做一个有界步骤。"""

    def __init__(
        self,
        store: EvolutionStore,
        *,
        baseline: BaselineReader,
        model: ModelExecutor,
        ids: IdStore,
        clock: Clock,
    ):
        self.store = store
        self.baseline = baseline
        self.model = model
        self.ids = ids
        self.clock = clock

    async def drive(self, run: dict[str, Any]) -> bool:
        """推进生成；返回 False 表示模型仍在途，当前轮询时刻未到。"""
        policy = get_policy(run["policy_id"])
        if policy is None:
            raise EvolutionError("POLICY_UNKNOWN", "运行引用的策略不存在")
        if policy.generator == "deterministic.v1":
            self._deterministic(run, policy)
            return True
        if policy.policy_id != "assisted.v1" or policy.fallback_generator is None:
            raise EvolutionError("POLICY_INVALID", "受管生成策略缺少显式降级配置")
        return await self._assisted(run, policy)

    def _deterministic(self, run: dict[str, Any], policy: PolicySpec) -> None:
        run_id = run["id"]
        units = [loads(row["payload_json"]) for row in unit_rows(self.store, run_id)]
        target = loads(run["target_json"])
        reference = TargetRef(target["id"], target["digest"], target["member"])
        produced = generate_baseline(reference, units)
        codes = list(dict.fromkeys(produced.warnings))
        proposals = [dict(item) for item in produced.proposals][: policy.max_candidates]
        if not proposals:
            codes.append("NO_CANDIDATES")
        generation: dict[str, Any] = {
            "requested": policy.policy_id,
            "used": "deterministic.v1",
            "degraded_reason": None,
            "model_call_id": None,
            "modeled_seqs": [],
            "evidence_truncated": False,
            "error_codes": codes,
        }
        candidate_ids = [self.ids.new_id() for _ in proposals]
        save_generation(
            self.store,
            run_id,
            generation,
            proposals,
            candidate_ids,
            next_stage="staging" if proposals else "proposing",
        )
        if not proposals:
            self.store.finish_run(run_id, status="completed", stage="proposing")

    async def _assisted(self, run: dict[str, Any], policy: PolicySpec) -> bool:
        run_id = run["id"]
        if is_cancelled(self.store, run_id):
            raise RunCancelledError(run_id)
        call = read_model_call(self.store, run_id)
        if call is None:
            return await self._start(run, policy)
        request = model_request(self.store, run_id)
        modeled, truncated = self._modeled(run_id, request)
        status = call["status"]
        if status == "succeeded":
            raw = loads(call["output_json"]) if call["output_json"] is not None else None
            return self._accept(run, policy, call, raw, modeled, truncated)
        if status == "failed":
            stored = loads(call["error_json"]) if call["error_json"] else {}
            code = (
                stored.get("code", "MODEL_FAILED") if isinstance(stored, dict) else "MODEL_FAILED"
            )
            return self._degrade(
                run, policy, modeled, truncated, _reason_from_code(str(code)), call
            )
        if status == "cancelled":
            return self._degrade(run, policy, modeled, truncated, "MODEL_CANCELLED", call)
        if status == "pending":
            return await self._submit(run, policy, call, request, modeled, truncated)
        if status == "submitted":
            return await self._poll(run, policy, call, modeled, truncated)
        raise EvolutionError("MODEL_CALL_INVALID", "模型调用检查点状态非法")

    async def _start(self, run: dict[str, Any], policy: PolicySpec) -> bool:
        target = loads(run["target_json"])
        try:
            snapshot = await self.baseline.read_baseline(
                version_id=target["id"], digest=target["digest"], member=target["member"]
            )
        except PortUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - 端口异常映射为基线不可用
            raise EvolutionError("BASELINE_UNAVAILABLE", "读取目标基线失败") from exc
        text = self._validated_baseline(run, snapshot)
        reference = TargetRef(target["id"], target["digest"], target["member"])
        items = evidence_items_for(self.store, run["id"])
        units = [loads(row["payload_json"]) for row in unit_rows(self.store, run["id"])]
        try:
            plan = build_model_request(policy, reference, text, items, units)
        except ModelInputTooLarge:
            return self._degrade(run, policy, [], False, "TARGET_TOO_LARGE_FOR_MODEL", None)
        key = "evolution:propose:" + run["id"]
        call = create_model_call(
            self.store, run["id"], client_request_key=key, request=plan.request
        )
        return await self._submit(
            run, policy, call, plan.request, list(plan.modeled_seqs), plan.evidence_truncated
        )

    @staticmethod
    def _validated_baseline(run: dict[str, Any], snapshot: Any) -> bytes:
        target = loads(run["target_json"])
        text = snapshot.text if isinstance(snapshot.text, (bytes, bytearray)) else None
        if (
            snapshot.version_id != target["id"]
            or snapshot.digest != target["digest"]
            or snapshot.member != target["member"]
            or text is None
        ):
            raise EvolutionError("BASELINE_MISMATCH", "基线身份或字节不符合运行固定目标")
        return bytes(text)

    def _modeled(self, run_id: str, request: dict[str, Any]) -> tuple[list[int], bool]:
        modeled: list[int] = []
        try:
            payload = json.loads(request.get("user_content", ""))
            if isinstance(payload, dict) and isinstance(payload.get("evidence"), list):
                seqs = {
                    item["seq"]
                    for item in payload["evidence"]
                    if isinstance(item, dict)
                    and isinstance(item.get("seq"), int)
                    and not isinstance(item.get("seq"), bool)
                }
                modeled = sorted(seqs)
        except TypeError, ValueError:
            modeled = []
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT item_count FROM evidence_snapshots WHERE run_id=?", (run_id,)
            ).fetchone()
        total = int(row["item_count"]) if row is not None else len(modeled)
        return modeled, len(modeled) < total

    def _degrade(
        self,
        run: dict[str, Any],
        policy: PolicySpec,
        modeled: list[int],
        truncated: bool,
        reason: str,
        call: dict[str, Any] | None,
    ) -> bool:
        """在模型技术失败时保存确定性基线，并在生成元数据里保留真实原因。"""
        run_id = run["id"]
        units = [loads(row["payload_json"]) for row in unit_rows(self.store, run_id)]
        target = loads(run["target_json"])
        reference = TargetRef(target["id"], target["digest"], target["member"])
        produced = generate_baseline(reference, units)
        codes = [_FALLBACK_WARNINGS.get(reason, "MODEL_FALLBACK")]
        for warning in produced.warnings:
            if warning not in codes:
                codes.append(warning)
        proposals = [dict(item) for item in produced.proposals][: policy.max_candidates]
        if not proposals:
            codes.append("NO_CANDIDATES")
        used = policy.fallback_generator or "deterministic.v1"
        invocation_id = call.get("invocation_id") if isinstance(call, dict) else None
        generation: dict[str, Any] = {
            "requested": policy.policy_id,
            "used": used,
            "degraded_reason": reason,
            "model_call_id": invocation_id if isinstance(invocation_id, str) else None,
            "modeled_seqs": modeled,
            "evidence_truncated": truncated,
            "error_codes": codes,
        }
        candidate_ids = [self.ids.new_id() for _ in proposals]
        save_generation(
            self.store,
            run_id,
            generation,
            proposals,
            candidate_ids,
            next_stage="staging" if proposals else "proposing",
        )
        if not proposals:
            self.store.finish_run(run_id, status="completed", stage="proposing")
        return True
