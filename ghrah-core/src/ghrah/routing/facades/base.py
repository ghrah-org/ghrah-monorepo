"""门面共用的旧结果归一化辅助。"""

from typing import cast

from ghrah.entity import (
    ActionOutcome,
    Effect,
)
from ghrah.routing.actions import Action
from ghrah.routing.codec import decode_vo

_MISSING = object()
_EFFECTS = frozenset(("NO_EFFECT", "EFFECT_OCCURRED", "UNKNOWN"))


def as_outcome(result: object, action: Action | None = None) -> ActionOutcome:
    """把服务结果归一为带动作输出 VO 的中性 ActionOutcome。"""
    if isinstance(result, ActionOutcome):
        if action is None:
            return result
        return ActionOutcome(decode_vo(action, result.value), result.effect)
    value = getattr(result, "value", _MISSING)
    effect = getattr(result, "reported_effect", _MISSING)
    if value is _MISSING or effect not in _EFFECTS:
        raise TypeError("旧服务没有返回可识别的结果信封")
    typed_value = decode_vo(action, value) if action is not None else value
    return ActionOutcome(typed_value, cast(Effect, effect))


def vo_outcome(action: Action, value: object, effect: Effect = "NO_EFFECT") -> ActionOutcome:
    """把门面直接构造的结果包装为动作声明的输出 VO。"""
    return ActionOutcome(decode_vo(action, value), effect)
