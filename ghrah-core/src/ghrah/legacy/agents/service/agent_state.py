"""按节点读取可继承的状态。执行权、租约和未采用的回执不在此视图内。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.branch_configuration import (
    BranchBinding,
    ConfigurationSnapshot,
    ToolMode,
)
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.service.branch_configuration import BranchConfigurations
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.chat.content import content_blocks
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.action_chain_nodes import ActionNodes
from ghrah.legacy.persistence.database import read_snapshot


@dataclass(frozen=True, slots=True)
class AbilityState:
    """显式选择与默认绑定的历史版本，不携带授权。"""

    tool_mode: ToolMode
    abilities: tuple[ToolRef, ...]
    bindings: tuple[BranchBinding, ...]
    defaults: tuple[BranchBinding, ...]


@dataclass(frozen=True, slots=True)
class ModelState:
    """节点生效的端点引用、生成参数和轮次限制。"""

    model_endpoint: str | None
    model_options: ModelOptions
    max_iterations: int
    communication_timeout: float


@dataclass(frozen=True, slots=True)
class AssemblyRules:
    """当前装配规则的可配置部分。"""

    system_prompt: str


@dataclass(frozen=True, slots=True)
class Declaration:
    """模型原始声明。参数保存为不可变 JSON，不读取调用的后续进度。"""

    call_id: str
    tool_name: str
    arguments: str
    visible_text: str
    binding_id: str | None
    tool_ref: str | None


@dataclass(frozen=True, slots=True)
class ContextEntry:
    """一次采用及其来源。工具结果只在对应采用节点上可见。"""

    node_id: str
    event_id: str
    kind: str
    turn_id: str
    sequence: int
    call_id: str | None
    message_id: str | None = None
    message: Message | None = None
    declarations: tuple[Declaration, ...] = ()
    decision_node_id: str | None = None
    result: str | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class Summary:
    """正式压缩采用的摘要以及被替代的轮次范围。"""

    node_id: str
    text: str
    first_turn_id: str
    last_turn_id: str
    through_sequence: int


@dataclass(frozen=True, slots=True)
class Context:
    """最近的完整摘要与此后仍可读取的有序原文。"""

    summary: Summary | None
    entries: tuple[ContextEntry, ...]


@dataclass(frozen=True, slots=True)
class AgentState:
    """一个节点可由新分支继承的四项值。"""

    context: Context
    ability: AbilityState
    model: ModelState
    assembly: AssemblyRules


# 事件中的 node_id 和 base_node_id 保留了冷热一致的状态边。
# 在完整检查点停止递归，之前的增量及其正文无需可读。
_PATH = """
WITH RECURSIVE path AS (
    SELECT node_id, base_node_id, kind, position FROM agent_events
    WHERE node_id=? AND agent_id=?
    UNION ALL
    SELECT e.node_id, e.base_node_id, e.kind, e.position
    FROM path p JOIN agent_events e ON e.node_id=p.base_node_id
    WHERE p.kind NOT IN ('root','summary_adopted') AND e.agent_id=? AND e.position<p.position
)
SELECT node_id, kind FROM path WHERE kind!='configuration_changed' ORDER BY position
"""

_BODY = """
SELECT e.node_id, e.event_id, e.kind, e.turn_id, d.sequence, e.call_id, e.error_code,
       m.message_id, m.text, m.blocks, link.project_id, link.room_id, r.text AS reply,
       c.decision_node_id, c.result
FROM json_each(?) ids
JOIN agent_events e ON e.node_id=ids.value AND e.agent_id=?
JOIN deliveries d ON d.delivery_id=e.delivery_id AND d.agent_id=e.agent_id
LEFT JOIN messages m ON m.message_id=CASE e.kind
    WHEN 'message_adopted' THEN d.message_id WHEN 'reply_adopted' THEN e.call_id END
LEFT JOIN room_message_links link ON link.message_id=m.message_id
LEFT JOIN action_model_replies r ON r.node_id=e.node_id
LEFT JOIN managed_tool_calls c ON e.kind='tool_returned' AND c.turn_id=e.turn_id
    AND c.call_id=e.call_id AND c.tool_name=e.tool_name AND c.state='returned'
ORDER BY ids.key
"""


def _unavailable(node_id: str) -> CoreError:
    return CoreError("AGENT_STATE_UNAVAILABLE", f"节点 {node_id} 的历史内容缺失或无效")


def _entries(db: sqlite3.Connection, agent: str, ids: list[str]) -> tuple[ContextEntry, ...]:
    if not ids:
        return ()
    encoded = json.dumps(ids)
    calls: dict[str, list[Declaration]] = {}
    for row in db.execute(
        """SELECT decision_node_id, call_id, tool_name, arguments, visible_text,
                  binding_id, tool_ref
           FROM json_each(?) ids JOIN managed_tool_calls c ON c.decision_node_id=ids.value
           ORDER BY ids.key, c.position""",
        (encoded,),
    ):
        calls.setdefault(row[0], []).append(Declaration(*row[1:]))
    entries = []
    for row in db.execute(_BODY, (encoded, agent)):
        address = tuple(row[:6])
        node, _, kind = address[:3]
        if node != ids[len(entries)]:
            raise _unavailable(ids[len(entries)])
        if kind in ("message_adopted", "reply_adopted") and row["message_id"]:
            room = (row["project_id"], row["room_id"]) if row["room_id"] is not None else None
            try:
                blocks = content_blocks(json.loads(row["blocks"]))
            except (TypeError, ValueError) as exc:
                raise _unavailable(node) from exc
            role = "user" if kind == "message_adopted" else "assistant"
            item = ContextEntry(
                *address,
                message_id=row["message_id"],
                message=Message(role, row["text"], blocks, room),
            )
        elif kind == "model_replied" and row["reply"] is not None:
            item = ContextEntry(
                *address,
                message=Message("assistant", row["reply"]),
                declarations=tuple(calls.get(node, ())),
            )
        elif kind == "tool_returned" and row["result"] is not None:
            decision = row["decision_node_id"]
            if not any(c.call_id == row["call_id"] for c in calls.get(decision, ())):
                raise _unavailable(node)
            item = ContextEntry(
                *address,
                decision_node_id=decision,
                result=row["result"],
                error_code=row["error_code"],
            )
        else:
            raise _unavailable(node)
        entries.append(item)
    if len(entries) != len(ids):
        raise _unavailable(ids[len(entries)])
    return tuple(entries)


def context_references(
    db: sqlite3.Connection, agent_id: str, node_id: str
) -> tuple[sqlite3.Row | None, list[str]]:
    """在调用方的读快照内取得完整检查点及按采用顺序排列的正文地址。"""
    path = db.execute(_PATH, (node_id, agent_id, agent_id)).fetchall()
    if not path or path[0]["kind"] not in ("root", "summary_adopted"):
        raise _unavailable(node_id)
    row = None
    retained = []
    if path[0]["kind"] == "summary_adopted":
        anchor = path[0]["node_id"]
        row = db.execute(
            "SELECT * FROM branch_summary_versions WHERE node_id=? AND agent_id=?",
            (anchor, agent_id),
        ).fetchone()
        if row is None:
            raise _unavailable(anchor)
        retained = json.loads(row["retained_nodes"])
        if (
            not isinstance(retained, list)
            or not all(isinstance(i, str) for i in retained)
            or len(set(retained)) != len(retained)
        ):
            raise _unavailable(anchor)
    return row, retained + [item["node_id"] for item in path[1:]]


def context_at(
    db: sqlite3.Connection, agent_id: str, node_id: str, *, turns: list[str] | None = None
) -> Context:
    """从最近的完整内容按顺序应用增量。纯配置提交不改变 Context。"""
    with read_snapshot(db):
        row, ids = context_references(db, agent_id, node_id)
        if turns is not None:
            # 摘要只读取本批原文，不能回到旧分支头越过已采用的摘要检查点。
            ids = [
                item[0]
                for item in db.execute(
                    """SELECT ids.value FROM json_each(?) ids
                       JOIN agent_events e ON e.node_id=ids.value
                       WHERE e.turn_id IN (SELECT value FROM json_each(?)) ORDER BY ids.key""",
                    (json.dumps(ids), json.dumps(turns)),
                )
            ]
        summary = (
            Summary(
                row["node_id"],
                row["summary"],
                row["first_turn_id"],
                row["last_turn_id"],
                row["through_sequence"],
            )
            if row
            else None
        )
        return Context(summary, _entries(db, agent_id, ids))


def state_at(db: sqlite3.Connection, agent_id: str, node_id: str) -> AgentState:
    """按原节点地址读取四项状态，不读取分支现值或发起任何外部调用。"""
    with read_snapshot(db):
        node = ActionNodes(db).node(agent_id, node_id)
        if node is None:
            raise CoreError("NODE_NOT_FOUND", "Agent 的状态节点不存在")
        snapshot = BranchConfigurations(db).at_node(node.branch_id, agent_id, node_id)
        return assemble_state(context_at(db, agent_id, node_id), snapshot)


def assemble_state(context: Context, snapshot: ConfigurationSnapshot) -> AgentState:
    """将同一节点的上下文和配置版本合成为可继承状态。"""
    config = snapshot.configuration
    return AgentState(
        context,
        AbilityState(config.tool_mode, config.abilities, config.bindings, snapshot.defaults),
        ModelState(
            config.model_endpoint,
            config.model_options,
            config.max_iterations,
            config.communication_timeout,
        ),
        AssemblyRules(config.system_prompt),
    )
