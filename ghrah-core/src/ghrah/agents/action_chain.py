"""读取 Agent 会话的链，并记录当前受管轮次的执行节点。"""

import sqlite3
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from ghrah.agents.directory import require_run, require_session
from ghrah.communication.queries import ANCESTORS, validate_page
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError
from ghrah.validation import identifier, text_value

type StepKind = Literal["model_requested", "model_replied", "tool_requested", "tool_returned"]


@dataclass(frozen=True, slots=True)
class ActionBranch:
    """会话内有稳定身份和最新节点引用的分支。"""

    branch_id: str
    session_id: str
    name: str
    head_node_id: str | None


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
        """读取有可见起点的分支及分支头。"""
        require_session(self._db, agent_id, session_id)
        rows = self._db.execute(
            "SELECT * FROM action_chain_branches WHERE session_id = ? "
            "AND head_node_id IS NOT NULL ORDER BY name",
            (session_id,),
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
        branch = self._branch(session_id, branch_id)
        upper_sequence = 2**63 - 1 if before is None else before - 1
        if branch.name == "main":
            rows = self._db.execute(
                """SELECT * FROM action_chain_nodes WHERE branch_id = ? AND sequence <= ?
                   ORDER BY sequence DESC LIMIT ?""",
                (branch_id, upper_sequence, limit),
            )
        else:
            rows = self._db.execute(
                ANCESTORS
                + """SELECT n.* FROM ancestors a JOIN action_chain_nodes n USING (node_id)
                WHERE n.sequence <= ? ORDER BY n.sequence DESC LIMIT ?""",
                (branch.head_node_id, upper_sequence, limit),
            )
        return tuple(ActionNode(**row) for row in rows)

    def _branch(self, session_id: str, branch_id: str) -> ActionBranch:
        row = self._db.execute(
            "SELECT * FROM action_chain_branches WHERE session_id = ? AND branch_id = ?",
            (session_id, branch_id),
        ).fetchone()
        if row is None:
            raise CoreError("BRANCH_NOT_FOUND", "会话的 ActionChain 分支不存在")
        return ActionBranch(**row)

    def fork(
        self, agent_id: str, session_id: str, source_branch_id: str, node_id: str, name: str
    ) -> ActionBranch:
        """将新分支头指向来源分支中的真实节点，原分支继续执行。"""
        require_session(self._db, agent_id, session_id)
        identifier(node_id, "节点标识")
        identifier(source_branch_id, "来源分支标识")
        text_value(name, "分支名称", max_length=128)
        source = self._branch(session_id, source_branch_id)
        match = self._db.execute(
            ANCESTORS + "SELECT 1 FROM ancestors WHERE node_id = ? LIMIT 1",
            (source.head_node_id, node_id),
        ).fetchone()
        if match is None:
            raise CoreError("NODE_NOT_FOUND", "节点不属于所选分支的历史")
        branch_id = uuid4().hex
        inserted = self._db.execute(
            """INSERT INTO action_chain_branches (branch_id, session_id, name, head_node_id)
               VALUES (?, ?, ?, ?) ON CONFLICT(session_id, name) DO NOTHING""",
            (branch_id, session_id, name, node_id),
        ).rowcount
        if not inserted:
            raise CoreError("BRANCH_NAME_CONFLICT", "会话下已有同名分支")
        return self._branch(session_id, branch_id)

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
        """在领取事务内沿目标分支头追加轮次起点。"""
        if not self._db.in_transaction:
            raise RuntimeError("ActionChain 轮次起点必须与投递领取共同提交")
        delivery = claim.turn.delivery
        session_id, branch_id = delivery.session_id, delivery.branch_id
        parent_id = self._branch(session_id, branch_id).head_node_id
        if parent_id is None:
            _, parent_id = self.ensure_main(session_id)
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

    def reserve_main(self, session_id: str) -> str:
        """在调用者的事务内取得或分配会话主分支地址，保留起点的按需创建。"""
        if not self._db.in_transaction:
            raise RuntimeError("主分支必须在事务内分配")
        row = self._db.execute(
            "SELECT branch_id FROM action_chain_branches WHERE session_id = ? AND name = 'main'",
            (session_id,),
        ).fetchone()
        if row is not None:
            return row["branch_id"]
        branch_id = uuid4().hex
        self._db.execute(
            "INSERT INTO action_chain_branches (branch_id, session_id, name) VALUES (?, ?, 'main')",
            (branch_id, session_id),
        )
        return branch_id

    def ensure_main(self, session_id: str) -> tuple[str, str]:
        """在调用者的事务内取得或建立会话的主分支和根。"""
        branch_id = self.reserve_main(session_id)
        head = self._db.execute(
            "SELECT head_node_id FROM action_chain_branches WHERE branch_id = ?", (branch_id,)
        ).fetchone()["head_node_id"]
        if head is None:
            head = uuid4().hex
            self._db.execute(
                "INSERT INTO action_chain_nodes (node_id, session_id, branch_id, kind) "
                "VALUES (?, ?, ?, 'root')",
                (head, session_id, branch_id),
            )
        return branch_id, head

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
