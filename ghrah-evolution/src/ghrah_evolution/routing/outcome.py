# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""路由执行结果、效果声明与中性调用上下文。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

__all__ = ["NO_EFFECT", "EFFECT_OCCURRED", "ActionOutcome", "CallContext", "Effect"]

Effect = Literal["NO_EFFECT", "EFFECT_OCCURRED"]
NO_EFFECT: Effect = "NO_EFFECT"
EFFECT_OCCURRED: Effect = "EFFECT_OCCURRED"
_EFFECTS: frozenset[str] = frozenset({"NO_EFFECT", "EFFECT_OCCURRED"})


@dataclass(frozen=True, slots=True)
class ActionOutcome:
    """一次动作执行的公开结果与真实效果。"""

    value: Any
    effect: Effect = NO_EFFECT

    def __post_init__(self) -> None:
        if self.effect not in _EFFECTS:
            raise ValueError(f"未知的 effect: {self.effect!r}")


@dataclass(frozen=True, slots=True)
class CallContext:
    """与传输无关的调用上下文；传输适配器负责把自身协议翻译进来。"""

    channel: str = ""
    principal: str | None = None
