"""将质检同步动作暴露为受管 Provider 的薄适配层。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult

from ..app import InspectionService
from ..contracts import QualityError

QUALITY_ACTIONS = (
    "inspection_submit",
    "inspection_get",
    "inspection_list",
    "inspection_cancel",
    "policy_list",
)
MUTATING_ACTIONS = frozenset(("inspection_submit", "inspection_cancel"))
QUALITY_SCHEME = {
    "name": "quality",
    "contract": "ghrah.quality/v1",
    "actions": list(QUALITY_ACTIONS),
}
NO_EFFECT_CODES = frozenset(
    (
        "INVALID_ARGUMENT",
        "UNKNOWN_ACTION",
        "POLICY_NOT_FOUND",
        "DEPENDENCY_UNAVAILABLE",
        "NOT_FOUND",
        "REVISION_CONFLICT",
        "ALREADY_TERMINAL",
        "INVALID_CURSOR",
        "IDEMPOTENCY_CONFLICT",
        "UNSUPPORTED_SUBJECT_KIND",
    )
)


@dataclass(frozen=True, slots=True)
class ProviderInvocation:
    """可单测的纯分发结果，不依赖 Kernel 连接或消息队列。"""

    value: dict[str, object]
    effect: str


def invoke_quality(
    service: InspectionService, action: str, arguments: dict[str, Any]
) -> ProviderInvocation:
    """同步分发到质检服务，并显式报告效果证据。"""
    if action not in QUALITY_ACTIONS:
        raise ProviderFault("UNKNOWN_ACTION", "方案未声明该质检动作", effect="NO_EFFECT")
    try:
        value = service.dispatch(action, arguments)
    except QualityError as exc:
        effect = "NO_EFFECT" if exc.code in NO_EFFECT_CODES else "UNKNOWN"
        raise ProviderFault(exc.code, exc.message, effect=effect) from exc
    return ProviderInvocation(
        value, "EFFECT_OCCURRED" if action in MUTATING_ACTIONS else "NO_EFFECT"
    )


def open_quality_resource(action: str | None = None) -> dict[str, object]:
    """打开根资源，列出本 Provider 支持的动作。"""
    if action not in (None, "/"):
        raise ProviderFault("NOT_FOUND", "质检资源不存在", effect="NO_EFFECT")
    return {
        "result": "opened",
        "provider_object_id": "/",
        "actions": list(QUALITY_ACTIONS),
    }


def make_provider(service: InspectionService, endpoint, enrollment: str) -> Provider:
    """组装 Kernel Provider；HTTP/Observer 授权仍由上层引导决定。"""

    def invoke_handler(context, action: str, arguments: Any) -> ProviderResult:
        del context
        result = invoke_quality(service, action, arguments)
        return ProviderResult(result.value, result.effect)

    return Provider(
        endpoint,
        enrollment,
        [QUALITY_SCHEME],
        open_handler=lambda context, path: open_quality_resource(path),
        invoke_handler=invoke_handler,
    )


async def serve_quality(service: InspectionService, endpoint, enrollment: str) -> None:
    """运行 Provider；由服务引导负责与 worker 同生命周期管理。"""
    provider = make_provider(service, endpoint, enrollment)
    await provider.serve()
