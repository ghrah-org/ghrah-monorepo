"""门面共用的旧结果归一化辅助。"""

from typing import cast

from ghrah.entity import (
    ActionOutcome,
    Effect,
)

_MISSING = object()
_EFFECTS = frozenset(("NO_EFFECT", "EFFECT_OCCURRED", "UNKNOWN"))


def as_outcome(result: object) -> ActionOutcome:
    """把旧服务返回的 ProviderResult 形状归一为中性 ActionOutcome。"""
    if isinstance(result, ActionOutcome):
        return result
    value = getattr(result, "value", _MISSING)
    effect = getattr(result, "reported_effect", _MISSING)
    if value is _MISSING or effect not in _EFFECTS:
        raise TypeError("旧服务没有返回可识别的结果信封")
    return ActionOutcome(value, cast(Effect, effect))
