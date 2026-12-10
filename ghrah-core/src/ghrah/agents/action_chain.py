"""读取 Agent 会话的链，并记录当前受管轮次的执行节点。"""

import sqlite3
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from ghrah.agents.branch_configuration import (
    BranchConfiguration,
    BranchConfigurations,
    ConfigurationSnapshot,
)
from ghrah.agents.directory import require_run, require_session
from ghrah.agents.retirement import require_live_agent
from ghrah.communication.queries import validate_page
from ghrah.communication.records import DeliveryClaim, TurnRecord
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_schema import ANCESTORS, ensure_main_root, reserve_main
from ghrah.validation import identifier, text_value

type StepKind = Literal[
    "model_requested", "model_replied", "tool_requested", "tool_returned", "turn_resumed"
]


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
    execution_generation: int


class ActionChains:
    """记录 Core 实际收到的受管执行事实。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self.configurations = BranchConfigurations(db)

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
        require_live_agent(self._db, agent_id)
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
        self.configurations.current(branch_id, session_id, node_id)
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

    def configuration(self, session_id: str, branch_id: str) -> ConfigurationSnapshot:
        """读取分支头对应的配置。"""
        head = self._branch(session_id, branch_id).head_node_id
        if head is None:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "分支尚无初始节点")
        return self.configurations.current(branch_id, session_id, head)

    def configure(
        self,
        session_id: str,
        branch_id: str,
        expected_head: str,
        configuration: BranchConfiguration,
    ) -> tuple[ConfigurationSnapshot, bool]:
        """在配置修订的分支头仍有效且空闲时追加节点。"""
        current = self.configuration(session_id, branch_id)
        if current.head_node_id != expected_head:
            raise CoreError("BRANCH_HEAD_CONFLICT", "分支头已经变化，请刷新配置")
        active = self._db.execute(
            """SELECT 1 FROM deliveries WHERE branch_id = ? AND state = 'processing'
               UNION ALL SELECT 1 FROM branch_compaction_requests
               WHERE branch_id = ? AND state = 'running' LIMIT 1""",
            (branch_id, branch_id),
        ).fetchone()
        if active:
            raise CoreError("CONTEXT_BUSY", "分支仍有活动轮次")
        if current.configuration == configuration:
            return current, False
        node_id = uuid4().hex
        self._db.execute(
            """INSERT INTO action_chain_nodes (node_id, session_id, branch_id, parent_node_id, kind)
               VALUES (?, ?, ?, ?, 'configuration_changed')""",
            (node_id, session_id, branch_id, expected_head),
        )
        return self.configurations.record(branch_id, node_id, configuration), True

    def admission_configuration(self, turn: TurnRecord, *, resume: bool) -> BranchConfiguration:
        """为候选轮次读取将使用的配置，保留主分支起点的按需创建。"""
        if resume:
            return self.claimed_configuration(turn).configuration
        delivery = turn.delivery
        branch = self._branch(delivery.session_id, delivery.branch_id)
        if branch.head_node_id is None:
            return self.configurations.seed(branch.session_id)
        return self.configurations.current(
            branch.branch_id, branch.session_id, branch.head_node_id, remember=False
        ).configuration

    def claimed_configuration(self, turn: TurnRecord) -> ConfigurationSnapshot:
        """从该轮起点的父边读取实际领取时固定的配置。"""
        row = self._db.execute(
            "SELECT parent_node_id FROM action_chain_nodes "
            "WHERE turn_id = ? AND kind = 'turn_started'",
            (turn.turn_id,),
        ).fetchone()
        if row is None:
            raise CoreError("STALE_DELIVERY", "领取尚未关联轮次起点")
        delivery = turn.delivery
        return self.configurations.at_node(delivery.branch_id, delivery.session_id, row[0])

    def begin(self, turn: TurnRecord) -> ConfigurationSnapshot:
        """在领取事务内固定分支配置并沿目标分支头追加轮次起点。"""
        if not self._db.in_transaction:
            raise RuntimeError("ActionChain 轮次起点必须与投递领取共同提交")
        delivery = turn.delivery
        session_id, branch_id = delivery.session_id, delivery.branch_id
        if self._branch(session_id, branch_id).head_node_id is None:
            self.ensure_main(session_id)
        snapshot = self.configuration(session_id, branch_id)
        self._db.execute(
            """INSERT INTO action_chain_nodes (
                   node_id, session_id, branch_id, parent_node_id, turn_id, instance_id, kind,
                   execution_generation
               ) VALUES (?, ?, ?, ?, ?, ?, 'turn_started', ?)""",
            (
                uuid4().hex,
                session_id,
                branch_id,
                snapshot.head_node_id,
                turn.turn_id,
                delivery.instance_id,
                delivery.execution_generation,
            ),
        )
        return snapshot

    def reserve_main(self, session_id: str) -> str:
        """在调用者的事务内取得或分配会话主分支地址，保留起点的按需创建。"""
        return reserve_main(self._db, session_id)

    def head(self, turn: TurnRecord) -> str:
        """读取已建立轮次的分支头，用作下一次提交的前置条件。"""
        head = self._branch(turn.delivery.session_id, turn.delivery.branch_id).head_node_id
        if head is None:
            raise CoreError("BRANCH_HEAD_CONFLICT", "轮次所属分支缺少链头")
        return head

    def ensure_main(self, session_id: str) -> tuple[str, str]:
        """在调用者的事务内取得或建立会话的主分支和根。"""
        branch_id, head = ensure_main_root(self._db, session_id)
        self.configurations.current(branch_id, session_id, head)
        return branch_id, head

    def step(
        self,
        claim: DeliveryClaim,
        kind: StepKind,
        *,
        call_id: str | None = None,
        tool_name: str | None = None,
        error_code: str | None = None,
        expected_head: str | None = None,
    ) -> str:
        """核验实例、领取及预期链头，返回本次追加的节点标识。"""
        node_id = uuid4().hex
        cursor = self._db.execute(
            """INSERT INTO action_chain_nodes (
                   node_id, session_id, branch_id, parent_node_id, turn_id, instance_id,
                   kind, call_id, tool_name, error_code, execution_generation
               )
               SELECT ?, n.session_id, n.branch_id, b.head_node_id, t.turn_id,
                      d.instance_id, ?, ?, ?, ?, d.execution_generation
               FROM turns t JOIN deliveries d USING (delivery_id)
               JOIN agent_runs r ON r.agent_id = d.agent_id AND r.instance_id = d.instance_id
               JOIN action_chain_nodes n ON n.turn_id = t.turn_id AND n.kind = 'turn_started'
               JOIN action_chain_branches b ON b.branch_id = n.branch_id
               WHERE t.turn_id = ? AND d.agent_id = ? AND d.instance_id = ?
                   AND d.state = 'processing' AND r.active AND d.execution_generation = ?
                   AND d.delivery_id = ? AND d.branch_id = ?
                   AND (? IS NULL OR b.head_node_id = ?)""",
            (
                node_id,
                kind,
                call_id,
                tool_name,
                error_code,
                claim.turn.turn_id,
                claim.run.agent_id,
                claim.run.instance_id,
                claim.turn.delivery.execution_generation,
                claim.turn.delivery.delivery_id,
                claim.turn.delivery.branch_id,
                expected_head,
                expected_head,
            ),
        )
        if cursor.rowcount != 1:
            require_run(self._db, claim.run)
            raise CoreError("STALE_DELIVERY", "轮次已失去写入 ActionChain 的资格")
        return node_id
