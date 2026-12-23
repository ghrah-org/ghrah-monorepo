"""将自进化同步动作暴露为 Kernel 受管 Provider 的薄适配层。

Provider action 名即 ``EvolutionService.dispatch`` 的动作名：
``run_submit/run_get/run_list/run_cancel/policy_list/candidate_get/
candidate_reassess/candidate_approve/candidate_reject/candidate_publish``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult

from .domain.models import EvolutionError
from .service import EvolutionService

EVOLUTION_ACTIONS = (
    "run_submit",
    "run_get",
    "run_list",
    "run_cancel",
    "policy_list",
    "candidate_get",
    "candidate_reassess",
    "candidate_approve",
    "candidate_reject",
    "candidate_publish",
)
MUTATING_ACTIONS = frozenset(
    (
        "run_submit",
        "run_cancel",
        "candidate_reassess",
        "candidate_approve",
        "candidate_reject",
        "candidate_publish",
    )
)
NO_EFFECT_CODES = frozenset(
    (
        "INVALID_ARGUMENT",
        "UNKNOWN_ACTION",
        "ACTION_NOT_FOUND",
        "POLICY_NOT_FOUND",
        "RUN_NOT_FOUND",
        "CANDIDATE_NOT_FOUND",
        "DEPENDENCY_UNAVAILABLE",
        "REVISION_CONFLICT",
        "ALREADY_TERMINAL",
        "INVALID_CURSOR",
        "IDEMPOTENCY_CONFLICT",
        "RUN_NOT_ACTIVE",
        "NOT_ELIGIBLE",
        "REPORT_EXPIRED",
        "GATE_CHANGED",
        "REVIEW_EXISTS",
        "RUN_CANCELLED",
        "CANDIDATE_INVALID",
        "ALREADY_PUBLISHED",
        "PUBLICATION_EXISTS",
        "PUBLICATION_FAILED",
        "REVIEW_REQUIRED",
        "REVIEW_MISMATCH",
        "APPROVAL_STALE",
        "NOTHING_TO_REASSESS",
    )
)
EVOLUTION_SCHEME = {
    "name": "evolution",
    "contract": "ghrah.evolution/v1",
    "actions": list(EVOLUTION_ACTIONS),
}


@dataclass(frozen=True, slots=True)
class ProviderInvocation:
    """可单测的纯分发结果，不依赖 Kernel 连接或消息队列。"""

    value: dict[str, object]
    effect: str


def invoke_evolution(
    service: EvolutionService,
    action: str,
    arguments: Any,
    *,
    principal: str = "unknown",
) -> ProviderInvocation:
    """同步分发一个自进化动作，并显式报告效果证据。"""
    if action not in EVOLUTION_ACTIONS:
        raise ProviderFault("UNKNOWN_ACTION", "方案未声明该自进化动作", effect="NO_EFFECT")
    if not isinstance(arguments, dict):
        raise ProviderFault("INVALID_ARGUMENT", "Provider 参数必须是对象", effect="NO_EFFECT")
    try:
        value = service.dispatch(action, arguments, principal=principal)
    except EvolutionError as exc:
        effect = "NO_EFFECT" if exc.code in NO_EFFECT_CODES else "UNKNOWN"
        raise ProviderFault(exc.code, exc.message, effect=effect) from exc
    return ProviderInvocation(
        value, "EFFECT_OCCURRED" if action in MUTATING_ACTIONS else "NO_EFFECT"
    )


def open_evolution_resource(action: str | None = None) -> dict[str, object]:
    """打开根资源，列出本 Provider 支持的动作。"""
    if action not in (None, "/"):
        raise ProviderFault("NOT_FOUND", "自进化资源不存在", effect="NO_EFFECT")
    return {
        "result": "opened",
        "provider_object_id": "/",
        "actions": list(EVOLUTION_ACTIONS),
    }


def make_provider(service: EvolutionService, endpoint: Any, enrollment: str) -> Provider:
    """组装 Kernel Provider；HTTP/Observer 授权仍由上层引导决定。"""

    def invoke_handler(context: Any, action: str, arguments: Any) -> ProviderResult:
        principal = getattr(context, "principal", None) or "unknown"
        result = invoke_evolution(service, action, arguments, principal=principal)
        return ProviderResult(result.value, result.effect)

    return Provider(
        endpoint,
        enrollment,
        [EVOLUTION_SCHEME],
        open_handler=lambda context, path: _open_resource(context, path),
        invoke_handler=invoke_handler,
    )


def _open_resource(context: Any, path: str | None) -> dict[str, object]:
    del context
    return open_evolution_resource(path)


async def serve_evolution(service: EvolutionService, endpoint: Any, enrollment: str) -> None:
    """运行 Provider；由服务引导负责与 Worker 同生命周期管理。"""
    provider = make_provider(service, endpoint, enrollment)
    await provider.serve()
