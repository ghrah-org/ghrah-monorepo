"""ActionChain 节点存取与按原分支父边寻址。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ghrah.communication.records import DeliveryClaim

type StepKind = Literal[
    "model_requested", "model_replied", "tool_requested", "tool_returned", "turn_resumed"
]

ANCESTORS = """WITH RECURSIVE
ancestors(node_id, parent_node_id, session_id, sequence, kind, turn_id) AS (
    SELECT node_id, parent_node_id, session_id, sequence, kind, turn_id
    FROM action_chain_nodes WHERE node_id = ?
    UNION ALL
    SELECT n.node_id, n.parent_node_id, n.session_id, n.sequence, n.kind, n.turn_id
    FROM action_chain_nodes n JOIN ancestors a
        ON (n.session_id, n.node_id) = (a.session_id, a.parent_node_id)
) """
# SQLite 在同一条 INSERT 中分配 AUTOINCREMENT 序号。ID 使用相同的高水位。
_NEXT_NODE_ID = """'node-v1-' || (
    COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'action_chain_nodes'), 0) + 1
)"""
_LAST_SEQUENCE = 2**63 - 1


@dataclass(frozen=True, slots=True)
class ActionNode:
    """单个持久执行节点，正文与回复沿轮次引用读取。"""

    sequence: int
    node_id: str
    session_id: str
    branch_id: str
    parent_node_id: str | None
    turn_id: str | None
    instance_id: str | None
    kind: str
    recorded_at: str
    call_id: str | None
    tool_name: str | None
    error_code: str | None
    execution_generation: int


def turn_parent(db: sqlite3.Connection, turn_id: str) -> str | None:
    """读取首领时的原父边，独立于起点节点的位置。"""
    row = db.execute(
        "SELECT parent_node_id FROM action_chain_turn_origins WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    return row[0] if row is not None else None


class ActionNodes:
    """为同一份节点事实维护点查、分支分页与追加。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def node(self, session_id: str, node_id: str) -> ActionNode | None:
        """按原会话和节点 ID 点查。"""
        row = self._db.execute(
            "SELECT * FROM action_chain_nodes WHERE session_id = ? AND node_id = ?",
            (session_id, node_id),
        ).fetchone()
        return ActionNode(**row) if row is not None else None

    def history(
        self,
        branch_id: str,
        head: str | None,
        *,
        main: bool,
        before: int | None,
        limit: int,
    ) -> tuple[ActionNode, ...]:
        """以原序号为排他上界，读取选定分支的可见历史。"""
        upper = _LAST_SEQUENCE if before is None else before - 1
        if main:
            rows = self._db.execute(
                """SELECT * FROM action_chain_nodes WHERE branch_id = ? AND sequence <= ?
                   ORDER BY sequence DESC LIMIT ?""",
                (branch_id, upper, limit),
            )
        else:
            # 父边每步只有一条，且序号递减。先取有界页，再给返回行排序。
            rows = self._db.execute(
                ANCESTORS
                + """, page AS MATERIALIZED (
                         SELECT node_id, sequence FROM ancestors WHERE sequence <= ? LIMIT ?
                     )
                     SELECT n.* FROM page p JOIN action_chain_nodes n USING (node_id)
                     ORDER BY p.sequence DESC""",
                (head, upper, limit),
            )
        return tuple(ActionNode(**row) for row in rows)

    def includes(self, head: str | None, node_id: str) -> bool:
        """检查节点是否属于从所选链头可达的父链。"""
        return (
            self._db.execute(
                ANCESTORS + "SELECT 1 FROM ancestors WHERE node_id = ? LIMIT 1", (head, node_id)
            ).fetchone()
            is not None
        )

    def append(
        self,
        session_id: str,
        branch_id: str,
        parent: str | None,
        kind: Literal["root", "configuration_changed", "summary_adopted", "turn_started"],
        *,
        turn_id: str | None = None,
        instance_id: str | None = None,
        generation: int = 0,
    ) -> str:
        """在当前 SQL 写入中追加根、配置、摘要或轮次起点。"""
        (row,) = self._db.execute(
            f"""INSERT INTO action_chain_nodes (
                   node_id, session_id, branch_id, parent_node_id, kind, turn_id, instance_id,
                   execution_generation
               ) VALUES ({_NEXT_NODE_ID}, ?, ?, ?, ?, ?, ?, ?) RETURNING node_id""",
            (session_id, branch_id, parent, kind, turn_id, instance_id, generation),
        ).fetchall()
        return row[0]

    def step(
        self,
        claim: DeliveryClaim,
        kind: StepKind,
        *,
        call_id: str | None,
        tool_name: str | None,
        error_code: str | None,
        expected_head: str | None,
    ) -> str | None:
        """核验当前领取与预期 Head，再追加一条执行事件。"""
        delivery = claim.turn.delivery
        rows = self._db.execute(
            f"""INSERT INTO action_chain_nodes (
                   node_id, session_id, branch_id, parent_node_id, turn_id, instance_id,
                   kind, call_id, tool_name, error_code, execution_generation
               )
               SELECT {_NEXT_NODE_ID}, n.session_id, n.branch_id, b.head_node_id, t.turn_id,
                      d.instance_id, ?, ?, ?, ?, d.execution_generation
               FROM turns t JOIN deliveries d USING (delivery_id)
               JOIN agent_runs r ON r.agent_id = d.agent_id AND r.instance_id = d.instance_id
               JOIN action_chain_turn_origins n USING (turn_id)
               JOIN action_chain_branches b ON b.branch_id = n.branch_id
               WHERE t.turn_id = ? AND d.agent_id = ? AND d.instance_id = ?
                   AND d.state = 'processing' AND r.active AND d.execution_generation = ?
                   AND d.delivery_id = ? AND d.branch_id = ?
                   AND (? IS NULL OR b.head_node_id = ?) RETURNING node_id""",
            (
                kind,
                call_id,
                tool_name,
                error_code,
                claim.turn.turn_id,
                claim.run.agent_id,
                claim.run.instance_id,
                delivery.execution_generation,
                delivery.delivery_id,
                delivery.branch_id,
                expected_head,
                expected_head,
            ),
        ).fetchall()
        return rows[0][0] if rows else None
