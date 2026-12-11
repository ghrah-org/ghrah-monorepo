"""在 Branch 读面连接 Agent 的逻辑空根与 Branch 历史。"""

import json
from dataclasses import asdict

from ghrah.agents.action_chain import ActionNode


def init_id(agent_id: str) -> str:
    """用持久 Agent 身份寻址唯一逻辑空根，兼容节点序号从一开始。"""
    return f"init-{agent_id}"


def init_data(agent_id: str) -> dict:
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


def node_data(node: ActionNode, agent_id: str) -> dict:
    """保留物理节点标识，在新读面将物理根接到 Agent 的逻辑根。"""
    result = {**asdict(node), "sequence": str(node.sequence)}
    del result["agent_id"]
    if node.kind == "root":
        result["parent_node_id"] = init_id(agent_id)
    return result


def history_items(
    rows: tuple[ActionNode, ...], *, limit: int, before: int | None, agent_id: str
) -> tuple[list[dict], str | None]:
    """使逻辑根只在分支历史末页出现，并参与相同的分页上限。"""
    items = [node_data(row, agent_id) for row in rows[:limit]]
    if len(rows) > limit:
        return items, items[-1]["sequence"]
    if before != 0:
        if len(items) == limit:
            return items, items[-1]["sequence"]
        items.append(init_data(agent_id))
    return items, None


def branch_cursor(order: str, branch: dict) -> str:
    """固定末行的排序值及分支标识，供后续页延续。"""
    if order == "id":
        return branch["branch_id"]
    field = "received_at" if order == "message" else "activity_at"
    return json.dumps((order, branch[field], branch["branch_id"]), separators=(",", ":"))
