"""Agent 执行槽的持久配置与发行版约束。"""

import sqlite3
from dataclasses import dataclass

from ghrah.errors import CoreError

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


def read_slot_policy(db: sqlite3.Connection, agent_id: str, limits: SlotLimits) -> SlotPolicy:
    """在持有领取事务时，用同一快照读出 Agent 当前的额度。"""
    row = db.execute(
        "SELECT configured_slots, revision FROM agent_execution_policies WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    return SlotPolicy(row[0], row[1], limits) if row is not None else SlotPolicy(None, 0, limits)


def write_slot_policy(
    db: sqlite3.Connection,
    agent_id: str,
    configured_slots: int | None,
    expected_revision: int,
    limits: SlotLimits,
) -> tuple[SlotPolicy, bool]:
    """以调用者事务中的独立修订写入或清除 Agent 覆盖值。"""
    if type(expected_revision) is not int or not 0 <= expected_revision < 2**53 - 1:
        raise CoreError("INVALID_ARGUMENT", "Agent 并发配置修订无效")
    if configured_slots is not None and (
        type(configured_slots) is not int or not 1 <= configured_slots <= limits.maximum
    ):
        raise CoreError("INVALID_ARGUMENT", f"Agent 槽位须为 1 到 {limits.maximum} 或继承发行版")
    current = read_slot_policy(db, agent_id, limits)
    if current.revision != expected_revision:
        raise CoreError("AGENT_EXECUTION_CONFLICT", "Agent 并发配置修订已经变化")
    if current.configured_slots == configured_slots:
        return current, False
    db.execute(
        """INSERT INTO agent_execution_policies (agent_id, configured_slots, revision)
           VALUES (?, ?, ?) ON CONFLICT (agent_id) DO UPDATE SET
               configured_slots = excluded.configured_slots, revision = excluded.revision""",
        (agent_id, configured_slots, current.revision + 1),
    )
    return SlotPolicy(configured_slots, current.revision + 1, limits), True
