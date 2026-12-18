"""Agent 执行槽的持久配置与发行版约束。"""

from dataclasses import dataclass

from ghrah_core.legacy.errors import CoreError

MAX_TURN_SLOTS = 4


@dataclass(frozen=True, slots=True)
class SlotLimits:
    """发行版给出的继承值和经过验证的槽位硬上限。"""

    default: int = 1
    maximum: int = MAX_TURN_SLOTS

    def __post_init__(self) -> None:
        if (
            type(self.default) is not int
            or type(self.maximum) is not int
            or not 1 <= self.default <= self.maximum <= MAX_TURN_SLOTS
        ):
            raise CoreError("INVALID_ARGUMENT", "发行版槽位须满足 1 ≤ 默认值 ≤ 上限 ≤ 4")


@dataclass(frozen=True, slots=True)
class SlotPolicy:
    """Agent 持久选择与当前发行版计算出的有效额度。"""

    configured_slots: int | None
    revision: int
    limits: SlotLimits

    @property
    def effective_slots(self) -> int:
        """保留原有配置，在发行版降低硬上限后使用受限额度。"""
        if self.configured_slots is None:
            return self.limits.default
        return min(self.configured_slots, self.limits.maximum)

    def wire(self) -> dict:
        """返回管理面核对和展示所需的额度及来源。"""
        return {
            "configured_slots": self.configured_slots,
            "effective_slots": self.effective_slots,
            "default_slots": self.limits.default,
            "max_slots": self.limits.maximum,
            "revision": self.revision,
        }
