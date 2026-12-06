"""读取 Agent 会话的链，并记录当前受管轮次的执行节点。"""

import sqlite3
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from ghrah.agents.directory import require_run, require_session
from ghrah.communication.queries import validate_page
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError

type StepKind = Literal["model_requested", "model_replied", "tool_requested", "tool_returned"]


@dataclass(frozen=True, slots=True)
class ActionBranch:
    """会话内有稳定身份和最新节点引用的分支。"""

    branch_id: str
    session_id: str
    name: str
    head_node_id: str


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


class ActionChains:
    """记录 Core 实际收到的受管执行事实。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def branches(self, agent_id: str, session_id: str) -> tuple[ActionBranch, ...]:
        """读取已存在的分支及分支头，尚未运行的会话返回空目录。"""
        require_session(self._db, agent_id, session_id)
        rows = self._db.execute(
            "SELECT * FROM action_chain_branches WHERE session_id = ? ORDER BY name", (session_id,)
        )
        return tuple(ActionBranch(**row) for row in rows)

    def history(
        self,
        agent_id: str,
        session_id: str,
        branch_id: str,
        *,
        before: int | None = None,
        limit: int = 30,
    ) -> tuple[ActionNode, ...]:
        """对属于该会话的分支倒序分页，游标取上一页最后一个节点的序号。"""
        require_session(self._db, agent_id, session_id)
        validate_page(0 if before is None else before, limit)
        branch = self._db.execute(
            "SELECT 1 FROM action_chain_branches WHERE session_id = ? AND branch_id = ?",
            (session_id, branch_id),
        ).fetchone()
        if branch is None:
            raise CoreError("BRANCH_NOT_FOUND", "会话的 ActionChain 分支不存在")
        upper_sequence = 2**63 - 1 if before is None else before - 1
        rows = self._db.execute(
            """SELECT * FROM action_chain_nodes WHERE branch_id = ? AND sequence <= ?
               ORDER BY sequence DESC LIMIT ?""",
            (branch_id, upper_sequence, limit),
        )
        return tuple(ActionNode(**row) for row in rows)

    def node(self, agent_id: str, session_id: str, node_id: str) -> ActionNode:
        """读取指定 Agent 会话内的单个节点。"""
        require_session(self._db, agent_id, session_id)
        row = self._db.execute(
            "SELECT * FROM action_chain_nodes WHERE session_id = ? AND node_id = ?",
            (session_id, node_id),
        ).fetchone()
        if row is None:
            raise CoreError("NODE_NOT_FOUND", "会话的 ActionChain 节点不存在")
        return ActionNode(**row)

    def begin(self, claim: DeliveryClaim) -> None:
        """在投递领取事务内初始化主分支并追加轮次起点。"""
        if not self._db.in_transaction:
            raise RuntimeError("ActionChain 轮次起点必须与投递领取共同提交")
        session_id = claim.turn.delivery.session_id
        branch = self._db.execute(
            "SELECT branch_id, head_node_id FROM action_chain_branches "
            "WHERE session_id = ? AND name = 'main'",
            (session_id,),
        ).fetchone()
        if branch is None:
            branch_id, root_id = uuid4().hex, uuid4().hex
            self._db.execute(
                "INSERT INTO action_chain_branches (branch_id, session_id, name) "
                "VALUES (?, ?, 'main')",
                (branch_id, session_id),
            )
            self._db.execute(
                "INSERT INTO action_chain_nodes (node_id, session_id, branch_id, kind) "
                "VALUES (?, ?, ?, 'root')",
                (root_id, session_id, branch_id),
            )
            branch = (branch_id, root_id)
        branch_id, parent_id = branch
        self._db.execute(
            """INSERT INTO action_chain_nodes (
                   node_id, session_id, branch_id, parent_node_id, turn_id, instance_id, kind
               ) VALUES (?, ?, ?, ?, ?, ?, 'turn_started')""",
            (
                uuid4().hex,
                session_id,
                branch_id,
                parent_id,
                claim.turn.turn_id,
                claim.run.instance_id,
            ),
        )

    def step(
        self,
        claim: DeliveryClaim,
        kind: StepKind,
        *,
        call_id: str | None = None,
        tool_name: str | None = None,
    ) -> None:
        """校验领取与实例后追加一步，保留稳定的调用引用。"""
        cursor = self._db.execute(
            """INSERT INTO action_chain_nodes (
                   node_id, session_id, branch_id, parent_node_id, turn_id, instance_id,
                   kind, call_id, tool_name
               )
               SELECT ?, n.session_id, n.branch_id, b.head_node_id, t.turn_id,
                      d.instance_id, ?, ?, ?
               FROM turns t JOIN deliveries d USING (delivery_id)
               JOIN agent_runs r ON r.agent_id = d.agent_id AND r.instance_id = d.instance_id
               JOIN action_chain_nodes n ON n.turn_id = t.turn_id AND n.kind = 'turn_started'
               JOIN action_chain_branches b ON b.branch_id = n.branch_id
               WHERE t.turn_id = ? AND d.agent_id = ? AND d.instance_id = ?
                   AND d.state = 'processing' AND r.active""",
            (
                uuid4().hex,
                kind,
                call_id,
                tool_name,
                claim.turn.turn_id,
                claim.run.agent_id,
                claim.run.instance_id,
            ),
        )
        if cursor.rowcount != 1:
            require_run(self._db, claim.run)
            raise CoreError("STALE_DELIVERY", "轮次已失去写入 ActionChain 的资格")
