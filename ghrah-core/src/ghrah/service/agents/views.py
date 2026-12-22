"""Agent 链读取面的纯投影：逻辑根、游标、分支与轮次视图。"""

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from ghrah.legacy.agents.service.action_chain import (
    ActionNode,
    init_id,
)
from ghrah.legacy.agents.service.management import turn_status
from ghrah.legacy.communication.records import (
    RoomAddress,
    TurnRecord,
)
from ghrah.legacy.errors import CoreError
from ghrah.service.messages.views import turn_data

PAGE_SIZE = 20


def init_data(agent_id: str) -> dict[str, Any]:
    """投影不携带执行信息、配置或工作范围的逻辑根。"""
    return {
        "node_id": init_id(agent_id),
        "kind": "init",
        "sequence": "0",
        "parent_node_id": None,
        "branch_id": None,
        "recorded_at": None,
        "turn_id": None,
        "instance_id": None,
        "call_id": None,
        "tool_name": None,
        "error_code": None,
        "execution_generation": 0,
    }


def node_data(node: ActionNode, agent_id: str) -> dict[str, Any]:
    """保留物理节点标识，在新读面将物理根接到 Agent 的逻辑根。"""
    result = {**asdict(node), "sequence": str(node.sequence)}
    del result["agent_id"]
    if node.kind == "root":
        result["parent_node_id"] = init_id(agent_id)
    return result


def history_items(
    rows: Sequence[ActionNode], *, limit: int, before: int | None, agent_id: str
) -> tuple[list[dict[str, Any]], str | None]:
    """使逻辑根只在分支历史末页出现，并参与相同的分页上限。"""
    items = [node_data(row, agent_id) for row in rows[:limit]]
    if len(rows) > limit:
        return items, items[-1]["sequence"]
    if before != 0:
        if len(items) == limit:
            return items, items[-1]["sequence"]
        items.append(init_data(agent_id))
    return items, None


def branch_cursor(order: str, branch: dict[str, Any]) -> str:
    """固定末行的排序值及分支标识，供后续页延续。"""
    if order == "id":
        return branch["branch_id"]
    field = "received_at" if order == "message" else "activity_at"
    return json.dumps((order, branch[field], branch["branch_id"]), separators=(",", ":"))


def branch_data(value: Any) -> dict[str, Any]:
    """把分支或分支投影归一为不含 Agent 归属的稳定读面字段。"""
    fields = value if isinstance(value, dict) else asdict(value)
    return {name: item for name, item in fields.items() if name != "agent_id"}


def message_room(project_id: str | None, room_id: str | None) -> RoomAddress | None:
    """把可选的 Project 与 Room 参数组装为已核验的消息地址。"""
    if room_id is None:
        return None
    if project_id is None:
        raise CoreError("INVALID_ARGUMENT", "Room 消息需要项目标识")
    return RoomAddress(project_id, room_id)


def history_before(before: str | None) -> int | None:
    """把线上的十进制游标转换为持久轮次顺序。"""
    if before is None:
        return None
    if (
        not isinstance(before, str)
        or not before.isascii()
        or not before.isdecimal()
        or not 1 <= len(before) <= 19
    ):
        raise CoreError("INVALID_ARGUMENT", "轮次历史游标无效")
    return int(before)


def turn_control_wire(turn: TurnRecord) -> dict[str, Any]:
    """按原投递投影可用于后续控制的目标、代次和状态。"""
    return {
        **turn_status(turn),
        "room_id": turn.message.room.room_id if turn.message.room else None,
    }


def turn_wire(turn: TurnRecord) -> dict[str, Any]:
    """投影持久轮次、实际收件分支和关联回复。"""
    return {**turn_data(turn), "room_id": turn.message.room.room_id if turn.message.room else None}
