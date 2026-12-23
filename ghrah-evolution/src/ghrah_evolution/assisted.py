"""受管模型调用的提交、轮询与结果校验；持久化检查点由调用方驱动。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from .domain.model_output import ProposalOutputError, parse_model_proposals
from .domain.models import parse_timestamp
from .domain.policies import PolicySpec
from .ports import Clock, IdStore, ModelExecutor, PortUnavailable
from .store.model_calls import (
    finish_model_call,
    mark_model_submitted,
    read_model_call,
    record_model_poll,
)
from .store.operations import is_cancelled
from .store.progress import save_generation
from .store.store import EvolutionStore, RunCancelledError

_POLL_DELAYS = (1.0, 2.0, 4.0, 5.0)
_FAILURE_CODES = {
    "MODEL_UNAVAILABLE",
    "MODEL_OUTPUT_INVALID",
    "MODEL_TIMEOUT",
    "MODEL_BUDGET_EXCEEDED",
    "MODEL_FAILED",
    "MODEL_CANCELLED",
}


def _error(code: str, message: str, retryable: bool = False) -> dict[str, Any]:
    return {"code": code, "message": message, "retryable": retryable}


def _reason_from_code(code: str) -> str:
    if code in _FAILURE_CODES:
        return code
    if code in ("DEPENDENCY_UNAVAILABLE", "MODEL_REJECTED"):
        return "MODEL_UNAVAILABLE"
    return "MODEL_FAILED"


def _failure(exc: Exception, fallback_code: str) -> tuple[dict[str, Any], str]:
    if isinstance(exc, PortUnavailable):
        code = exc.code if isinstance(exc.code, str) and exc.code else fallback_code
        message = exc.message if isinstance(exc.message, str) else "模型端口调用失败"
        return _error(code, message, exc.retryable), _reason_from_code(code)
    return _error(fallback_code, "模型端口调用失败", False), _reason_from_code(fallback_code)


class AssistedExecution:
    """执行有界模型提交/轮询，并把成功文本转成经 schema 验证的候选。"""

    store: EvolutionStore
    model: ModelExecutor
    clock: Clock
    ids: IdStore

    def _degrade(
        self,
        run: dict[str, Any],
        policy: PolicySpec,
        modeled: list[int],
        truncated: bool,
        reason: str,
        call: dict[str, Any] | None,
    ) -> bool:
        raise NotImplementedError

    async def cancel_inflight(self, run_id: str) -> None:
        """运行取消时尽力取消在途调用；本地终态 CAS 保证迟到结果不可覆盖。"""
        call = read_model_call(self.store, run_id)
        if call is None or call["status"] not in ("pending", "submitted"):
            return
        invocation_id = call["invocation_id"]
        if call["status"] == "submitted" and isinstance(invocation_id, str) and invocation_id:
            await self._cancel_best_effort(invocation_id)
        finish_model_call(
            self.store,
            run_id,
            status="cancelled",
            error=_error("MODEL_CANCELLED", "运行已取消"),
            invocation_id=invocation_id if isinstance(invocation_id, str) else None,
        )

    async def _submit(
        self,
        run: dict[str, Any],
        policy: PolicySpec,
        call: dict[str, Any],
        request: dict[str, Any],
        modeled: list[int],
        truncated: bool,
    ) -> bool:
        try:
            receipt = await self.model.submit(
                client_request_key=call["client_request_key"], request=request
            )
        except Exception as exc:  # noqa: BLE001 - 模型技术失败统一显式降级
            error, reason = _failure(exc, "MODEL_FAILED")
            finish_model_call(
                self.store,
                run["id"],
                status="failed",
                error=error,
                invocation_id=call["invocation_id"],
            )
            return self._degrade(run, policy, modeled, truncated, reason, {"status": "failed"})
        invocation_id = getattr(receipt, "invocation_id", None)
        if not isinstance(invocation_id, str) or not invocation_id:
            error = _error("MODEL_RESULT_INVALID", "模型网关回执缺少调用标识")
            finish_model_call(self.store, run["id"], status="failed", error=error)
            return self._degrade(run, policy, modeled, truncated, "MODEL_FAILED", None)
        status = getattr(receipt, "status", "")
        mark_model_submitted(
            self.store,
            run["id"],
            invocation_id,
            status=status if isinstance(status, str) and status else "submitted",
        )
        if is_cancelled(self.store, run["id"]):
            raise RunCancelledError(run["id"])
        return True

    async def _poll(
        self,
        run: dict[str, Any],
        policy: PolicySpec,
        call: dict[str, Any],
        modeled: list[int],
        truncated: bool,
    ) -> bool:
        now = self.clock.now()
        if call["next_poll_at"]:
            try:
                if now.timestamp() < float(call["next_poll_at"]):
                    return False
            except TypeError, ValueError:
                pass
        invocation_id = call["invocation_id"]
        if not isinstance(invocation_id, str) or not invocation_id:
            finish_model_call(
                self.store,
                run["id"],
                status="failed",
                error=_error("MODEL_CALL_INVALID", "已受理模型调用缺少标识"),
            )
            return self._degrade(run, policy, modeled, truncated, "MODEL_FAILED", None)
        try:
            result = await self.model.get(invocation_id)
        except Exception as exc:  # noqa: BLE001 - 模型技术失败统一显式降级
            error, reason = _failure(exc, "MODEL_FAILED")
            finish_model_call(
                self.store,
                run["id"],
                status="failed",
                error=error,
                invocation_id=invocation_id,
            )
            return self._degrade(
                run,
                policy,
                modeled,
                truncated,
                reason,
                {"status": "failed", "invocation_id": invocation_id},
            )
        if is_cancelled(self.store, run["id"]):
            raise RunCancelledError(run["id"])
        status = getattr(result, "status", None)
        if status in ("queued", "running", "submitting", "pending"):
            created = parse_timestamp(call["created_at"])
            assert policy.timeout_seconds is not None
            if now - created >= timedelta(seconds=policy.timeout_seconds):
                await self._cancel_best_effort(invocation_id)
                error = _error("MODEL_TIMEOUT", "模型调用超过策略时限")
                finish_model_call(
                    self.store,
                    run["id"],
                    status="failed",
                    error=error,
                    invocation_id=invocation_id,
                )
                return self._degrade(
                    run,
                    policy,
                    modeled,
                    truncated,
                    "MODEL_TIMEOUT",
                    {"status": "failed", "invocation_id": invocation_id},
                )
            attempts = int(call["attempts"] or 0)
            delay = _POLL_DELAYS[min(max(attempts - 1, 0), len(_POLL_DELAYS) - 1)]
            record_model_poll(
                self.store,
                run["id"],
                next_poll_at=now.timestamp() + delay,
                attempts=attempts + 1,
            )
            return False
        if status == "succeeded":
            return self._accept(
                run, policy, call, getattr(result, "output_text", None), modeled, truncated
            )
        if status == "failed":
            code = getattr(result, "error_code", None) or "MODEL_FAILED"
            reason = _reason_from_code(str(code))
            finish_model_call(
                self.store,
                run["id"],
                status="failed",
                error=_error(str(code), "模型调用返回失败", reason == "MODEL_UNAVAILABLE"),
                invocation_id=invocation_id,
            )
            return self._degrade(
                run,
                policy,
                modeled,
                truncated,
                reason,
                {"status": "failed", "invocation_id": invocation_id},
            )
        if status == "cancelled":
            finish_model_call(
                self.store,
                run["id"],
                status="cancelled",
                error=_error("MODEL_CANCELLED", "模型调用被取消"),
                invocation_id=invocation_id,
            )
            return self._degrade(
                run,
                policy,
                modeled,
                truncated,
                "MODEL_CANCELLED",
                {"status": "cancelled", "invocation_id": invocation_id},
            )
        finish_model_call(
            self.store,
            run["id"],
            status="failed",
            error=_error("MODEL_RESULT_INVALID", "模型网关返回未知状态"),
            invocation_id=invocation_id,
        )
        return self._degrade(
            run,
            policy,
            modeled,
            truncated,
            "MODEL_FAILED",
            {"status": "failed", "invocation_id": invocation_id},
        )

    def _accept(
        self,
        run: dict[str, Any],
        policy: PolicySpec,
        call: dict[str, Any],
        raw_output: Any,
        modeled: list[int],
        truncated: bool,
    ) -> bool:
        run_id = run["id"]
        invocation_id = call["invocation_id"]
        try:
            if not isinstance(raw_output, str):
                raise ProposalOutputError("模型未返回文本输出")
            proposals = parse_model_proposals(
                raw_output, allowed_seqs=set(modeled), generator=policy.generator
            )
        except ProposalOutputError as exc:
            error = _error("MODEL_OUTPUT_INVALID", str(exc))
            if call["status"] != "succeeded":
                finish_model_call(
                    self.store,
                    run_id,
                    status="failed",
                    output={"invalid_output": True},
                    error=error,
                    invocation_id=invocation_id,
                )
            return self._degrade(
                run,
                policy,
                modeled,
                truncated,
                "MODEL_OUTPUT_INVALID",
                {"status": "failed", "invocation_id": invocation_id},
            )
        if call["status"] != "succeeded":
            finish_model_call(
                self.store,
                run_id,
                status="succeeded",
                output=raw_output,
                invocation_id=invocation_id,
            )
        proposals = proposals[: policy.max_candidates]
        codes = ["EVIDENCE_TRUNCATED"] if truncated else []
        if not proposals:
            codes.append("NO_CANDIDATES")
        generation: dict[str, Any] = {
            "requested": policy.policy_id,
            "used": policy.generator,
            "degraded_reason": None,
            "model_call_id": invocation_id,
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

    async def _cancel_best_effort(self, invocation_id: str) -> None:
        try:
            await self.model.cancel(invocation_id)
        except Exception:  # noqa: BLE001 - 取消是尽力而为，不覆盖本地取消事实
            return
