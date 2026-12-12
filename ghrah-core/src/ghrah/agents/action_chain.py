"""读取 Agent 的分支，并记录当前受管轮次的执行节点。"""

import json
import sqlite3
from contextlib import AbstractContextManager
from dataclasses import dataclass
from uuid import uuid4

from ghrah.agents.agent_state import AgentState, state_at
from ghrah.agents.branch_configuration import (
    BranchConfiguration,
    BranchConfigurations,
    ConfigurationSnapshot,
)
from ghrah.agents.chain_inspection import ChainInspection
from ghrah.agents.configuration_updates import pending, register
from ghrah.agents.directory import require_agent
from ghrah.agents.retirement import require_live_agent
from ghrah.communication.queries import validate_page
from ghrah.communication.records import DeliveryClaim, DeliveryView, TurnRecord
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_nodes import ActionNode as ActionNode
from ghrah.persistence.action_chain_nodes import ActionNodes, turn_parent
from ghrah.persistence.action_chain_nodes import StepKind as StepKind
from ghrah.persistence.action_chain_schema import reserve_main
from ghrah.persistence.branch_management_schema import require_writable_branch
from ghrah.persistence.database import read_snapshot, write_scope
from ghrah.validation import identifier, text_value

_BRANCH_FIELDS = """
b.branch_id, b.agent_id, COALESCE(b.display_name, b.name) AS name,
b.head_node_id, b.archived, (b.name = 'main') AS is_main
"""


def init_id(agent_id: str) -> str:
    """用持久 Agent 身份寻址唯一逻辑空根，兼容节点序号从一开始。"""
    return f"init-{agent_id}"


@dataclass(frozen=True, slots=True)
class ActionBranch:
    """Agent 下有稳定身份和最新节点引用的分支。"""

    branch_id: str
    agent_id: str
    name: str
    head_node_id: str | None
    archived: bool
    is_main: bool


class ActionChains:
    """记录 Core 实际收到的受管执行事实。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self.configurations = BranchConfigurations(db)
        self.nodes = ActionNodes(db)
        self.events = self.nodes.events
        self.inspection = ChainInspection(db, self.nodes)

    def snapshot(self) -> AbstractContextManager[None]:
        """固定节点详情、分支血缘和统计共同使用的读取视图。"""
        return read_snapshot(self._db)

    def branches(self, agent_id: str) -> tuple[ActionBranch, ...]:
        """读取有可见起点的分支及分支头。"""
        require_agent(self._db, agent_id)
        rows = self._db.execute(
            f"SELECT {_BRANCH_FIELDS} FROM action_chain_branches b WHERE b.agent_id = ? "
            "AND b.head_node_id IS NOT NULL ORDER BY b.archived, name",
            (agent_id,),
        )
        return tuple(_branch_record(row) for row in rows)

    def directory(
        self,
        agent_id: str,
        *,
        after: str | None = None,
        limit: int = 21,
        branch_id: str | None = None,
        order: str = "id",
    ) -> tuple[tuple[ActionBranch, dict], ...]:
        """按 Agent 分页列出持久分支及其当前头。"""
        fields = {"id": "branch_id", "message": "received_at", "activity": "head_recorded_at"}
        if not isinstance(order, str) or order not in fields:
            raise CoreError("INVALID_ARGUMENT", "分支排序无效")
        if branch_id is not None:
            identifier(branch_id, "分支标识")
            if after is not None:
                raise CoreError("INVALID_ARGUMENT", "精确分支查询不使用分页游标")
        clauses = ["b.agent_id = ?", "b.head_node_id IS NOT NULL"]
        arguments = [agent_id]
        require_agent(self._db, agent_id)
        if branch_id is not None:
            clauses.append("b.branch_id = ?")
            arguments.append(branch_id)
        paging, position = "", ()
        if after is not None:
            if order == "id":
                identifier(after, "分支目录游标")
                paging, position = "WHERE branch_id > ?", (after,)
            else:
                order_time, order_id = _activity_cursor(after, order)
                field = fields[order]
                paging = f"WHERE COALESCE({field}, '') < ? OR ({field} IS ? AND branch_id > ?)"
                position = (order_time or "", order_time, order_id)
        sort = "branch_id" if order == "id" else f"{fields[order]} DESC, branch_id"
        rows = self._db.execute(
            f"""WITH directory AS (
                SELECT {_BRANCH_FIELDS}, b.head_recorded_at,
                    (SELECT MAX(d.submitted_at) FROM deliveries d
                     WHERE d.branch_id = b.branch_id) AS received_at
                FROM action_chain_branches b
                WHERE {" AND ".join(clauses)}
            ) SELECT * FROM directory {paging} ORDER BY {sort} LIMIT ?""",
            (*arguments, *position, limit),
        )
        return tuple(
            (
                _branch_record(row),
                {"received_at": row["received_at"], "activity_at": row["head_recorded_at"]},
            )
            for row in rows
        )

    def read_branch(self, agent_id: str, branch_id: str) -> ActionBranch:
        """读取指定 Agent 的持久分支和当前头。"""
        identifier(branch_id, "分支标识")
        return self._branch(agent_id, branch_id)

    def history(
        self,
        agent_id: str,
        branch_id: str,
        *,
        before: int | None = None,
        limit: int = 30,
    ) -> tuple[ActionNode, ...]:
        """对属于该 Agent的分支倒序分页，游标取上一页最后一个节点的序号。"""
        require_agent(self._db, agent_id)
        validate_page(0 if before is None else before, limit)
        branch = self._branch(agent_id, branch_id)
        return self.nodes.history(
            agent_id,
            branch_id,
            branch.head_node_id,
            main=branch.is_main,
            before=before,
            limit=limit,
        )

    def _branch(self, agent_id: str, branch_id: str) -> ActionBranch:
        row = self._db.execute(
            f"SELECT {_BRANCH_FIELDS} FROM action_chain_branches b "
            "WHERE b.agent_id = ? AND b.branch_id = ?",
            (agent_id, branch_id),
        ).fetchone()
        if row is None:
            raise CoreError("BRANCH_NOT_FOUND", "Agent 的 ActionChain 分支不存在")
        return _branch_record(row)

    def create_from_init(
        self,
        agent_id: str,
        name: str,
        configuration: BranchConfiguration,
    ) -> tuple[ActionBranch, str]:
        """从存储范围的空根创建分支，并固定分支自己的初始配置。"""
        self.ensure_main(agent_id)
        (base_node_id,) = self._db.execute(
            "SELECT node_id FROM action_chain_nodes WHERE agent_id = ? AND kind = 'root'",
            (agent_id,),
        ).fetchone()
        root = self.nodes.node(agent_id, base_node_id)
        assert root is not None
        branch_id = self._insert_branch(
            agent_id, base_node_id, name, root.recorded_at, root.branch_id
        )
        head = self.nodes.append(agent_id, branch_id, base_node_id, "configuration_changed")
        self.configurations.record(branch_id, head, configuration)
        return self._branch(agent_id, branch_id), base_node_id

    def fork(
        self,
        agent_id: str,
        source_branch_id: str,
        node_id: str,
        name: str,
        *,
        terminal_only: bool = False,
        checked: bool = False,
    ) -> ActionBranch:
        """将新分支头指向来源分支中的真实节点，原分支继续执行。"""
        with write_scope(self._db):
            require_agent(self._db, agent_id)
            require_live_agent(self._db, agent_id)
            identifier(node_id, "节点标识")
            identifier(source_branch_id, "来源分支标识")
            text_value(name, "分支名称", max_length=128)
            source = self._branch(agent_id, source_branch_id)
            match = self.nodes.node(agent_id, node_id)
            if match is None or not self.nodes.includes(agent_id, source.head_node_id, node_id):
                raise CoreError("NODE_NOT_FOUND", "节点不属于所选分支的历史")
            if terminal_only and not self.nodes.settlement(match, source_branch_id):
                raise CoreError("INVALID_ARGUMENT", "该节点不是已结算轮次的结尾")
            self.state_at(agent_id, node_id)
            branch_id = self._insert_branch(
                agent_id, node_id, name, match.recorded_at, source_branch_id
            )
            self.configurations.current(branch_id, agent_id, node_id)
            return self._branch(agent_id, branch_id)

    def _check_name(self, agent_id: str, name: str, *, excluding: str = "") -> None:
        row = self._db.execute(
            """SELECT 1 FROM action_chain_branches b
               WHERE b.agent_id = ? AND COALESCE(b.display_name, b.name) = ?
                 AND b.branch_id != ?""",
            (agent_id, name, excluding),
        ).fetchone()
        if row is not None:
            raise CoreError("BRANCH_NAME_CONFLICT", "该 Agent 已有同名分支")

    def _insert_branch(
        self, agent_id: str, base_node_id: str, name: str, recorded_at: str, source_branch_id: str
    ) -> str:
        self._check_name(agent_id, name)
        branch_id = uuid4().hex
        self._db.execute(
            """INSERT INTO action_chain_branches
               (branch_id, agent_id, name, head_node_id, head_recorded_at, display_name,
                source_branch_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (branch_id, agent_id, branch_id, base_node_id, recorded_at, name, source_branch_id),
        )
        return branch_id

    def rename(
        self, agent_id: str, branch_id: str, expected_name: str, name: str
    ) -> tuple[ActionBranch, bool]:
        """核对显示名称后更新分支元数据，保留内部主分支身份。"""
        current = self._branch(agent_id, branch_id)
        if current.name == name:
            return current, False
        require_writable_branch(self._db, branch_id)
        if current.name != expected_name:
            raise CoreError("BRANCH_CHANGED", "分支名称已更新，请刷新后重试")
        self._check_name(agent_id, name, excluding=branch_id)
        self._db.execute(
            "UPDATE action_chain_branches SET display_name = ? WHERE branch_id = ?",
            (name, branch_id),
        )
        return self._branch(agent_id, branch_id), True

    def archive(self, agent_id: str, branch_id: str) -> tuple[ActionBranch, bool]:
        """归档没有未结算工作的分支。"""
        with write_scope(self._db):
            branch = self._branch(agent_id, branch_id)
            if branch.archived:
                return branch, False
            busy = self._db.execute(
                """SELECT 1 FROM deliveries WHERE branch_id = ?
                       AND state IN ('pending', 'processing', 'paused', 'resume_queued')
                   UNION ALL SELECT 1 FROM branch_compaction_requests
                       WHERE branch_id = ? AND state IN ('queued', 'running') LIMIT 1""",
                (branch_id, branch_id),
            ).fetchone()
            if busy:
                raise CoreError("CONTEXT_BUSY", "该分支仍有未结束的工作")
            self._db.execute(
                "UPDATE action_chain_branches SET archived = 1 WHERE branch_id = ?", (branch_id,)
            )
            return self._branch(agent_id, branch_id), True

    def require_writable(self, agent_id: str, branch_id: str) -> ActionBranch:
        """核对分支归属及写入状态后返回当前分支。"""
        branch = self._branch(agent_id, branch_id)
        require_live_agent(self._db, agent_id)
        require_writable_branch(self._db, branch_id)
        return branch

    def node(self, agent_id: str, node_id: str) -> ActionNode:
        """读取指定 Agent 下的单个节点。"""
        require_agent(self._db, agent_id)
        node = self.nodes.node(agent_id, node_id)
        if node is None:
            raise CoreError("NODE_NOT_FOUND", "Agent 的 ActionChain 节点不存在")
        return node

    def fork_reason(self, node: ActionNode, branch_id: str | None = None) -> str | None:
        """返回管理面从该节点派生时会遇到的状态限制。"""
        try:
            if branch_id is not None:
                self.visible_head(node.agent_id, branch_id, node.node_id)
            self.state_at(node.agent_id, node.node_id)
        except CoreError as exc:
            return str(exc)
        return None

    def state_at(self, agent_id: str, node_id: str) -> AgentState:
        """读取本 Agent 的可继承状态，事件标识不能用作节点标识。"""
        return state_at(self._db, agent_id, node_id)

    def visible_head(self, agent_id: str, branch_id: str, node_id: str) -> str:
        """核对节点在所选分支的父链上，返回该分支的有效链头。"""
        branch = self._branch(agent_id, branch_id)
        if branch.head_node_id is None or not self.nodes.includes(
            agent_id, branch.head_node_id, node_id
        ):
            raise CoreError("NODE_NOT_FOUND", "节点不属于所选分支的历史")
        return branch.head_node_id

    def configuration(self, agent_id: str, branch_id: str) -> ConfigurationSnapshot:
        """读取分支头对应的配置。"""
        head = self._branch(agent_id, branch_id).head_node_id
        if head is None:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "分支尚无初始节点")
        return self.configurations.current(branch_id, agent_id, head)

    def configure(
        self,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: BranchConfiguration,
        *,
        request_id: str | None = None,
        expected_revision: str | None = None,
    ) -> tuple[ConfigurationSnapshot, bool]:
        """空闲时直接写入，运行中登记有序的候选配置。"""
        with write_scope(self._db):
            self.require_writable(agent_id, branch_id)
            current = self.configuration(agent_id, branch_id)
            if current.head_node_id != expected_head:
                raise CoreError("BRANCH_HEAD_CONFLICT", "分支头已经变化，请刷新配置")
            queued = register(
                self._db, current, configuration, request_id or uuid4().hex, expected_revision
            )
            if queued is not None:
                return current, queued
            node_id = self.nodes.append(agent_id, branch_id, expected_head, "configuration_changed")
            return self.configurations.record(branch_id, node_id, configuration), True

    def admission_configuration(self, turn: DeliveryView, *, resume: bool) -> BranchConfiguration:
        """为候选轮次读取将使用的配置，保留主分支起点的按需创建。"""
        if resume:
            assert isinstance(turn, TurnRecord)
            return self.claimed_configuration(turn).configuration
        delivery = turn.delivery
        branch = self._branch(delivery.agent_id, delivery.branch_id)
        if branch.head_node_id is None:
            return self.configurations.seed(branch.agent_id)
        if updates := pending(self._db, branch.branch_id):
            return updates[-1].configuration
        return self.configurations.current(
            branch.branch_id, branch.agent_id, branch.head_node_id, remember=False
        ).for_admission()

    def claimed_configuration(self, turn: TurnRecord) -> ConfigurationSnapshot:
        """恢复最近迭代的配置，尚未固定输入时回到轮次起点。"""
        row = self._db.execute(
            """SELECT state_node_id FROM model_iterations WHERE turn_id=?
               ORDER BY iteration DESC LIMIT 1""",
            (turn.turn_id,),
        ).fetchone()
        parent = row[0] if row else turn_parent(self._db, turn.turn_id)
        if parent is None:
            raise CoreError("STALE_DELIVERY", "领取尚未关联轮次起点")
        delivery = turn.delivery
        return self.configurations.at_node(delivery.branch_id, delivery.agent_id, parent)

    def begin(self, turn: TurnRecord) -> ConfigurationSnapshot:
        """在领取事务内固定分支配置并沿目标分支头追加轮次起点。"""
        if not self._db.in_transaction:
            raise RuntimeError("ActionChain 轮次起点必须与投递领取共同提交")
        delivery = turn.delivery
        agent_id, branch_id = delivery.agent_id, delivery.branch_id
        if self._branch(agent_id, branch_id).head_node_id is None:
            self.ensure_main(agent_id)
        snapshot = self.configuration(agent_id, branch_id)
        self._db.execute(
            "INSERT INTO action_chain_turn_origins VALUES (?, ?, ?, ?)",
            (turn.turn_id, agent_id, branch_id, snapshot.head_node_id),
        )
        self._db.execute(
            """INSERT INTO agent_events (agent_id, branch_id, kind, base_node_id,
                turn_id, delivery_id, instance_id, execution_generation, cause_id)
               SELECT ?, ?, 'turn_started', ?, ?, ?, ?, ?, event_id
               FROM agent_events WHERE delivery_id=? AND kind='delivery_accepted'""",
            (
                agent_id,
                branch_id,
                snapshot.head_node_id,
                turn.turn_id,
                delivery.delivery_id,
                delivery.instance_id,
                delivery.execution_generation,
                delivery.delivery_id,
            ),
        )
        self.nodes.append(
            agent_id,
            branch_id,
            snapshot.head_node_id,
            "message_adopted",
            turn_id=turn.turn_id,
            instance_id=delivery.instance_id,
            generation=delivery.execution_generation,
        )
        return snapshot

    def adopt_reply(self, turn: TurnRecord, reply_id: str) -> None:
        """直接回复由宿主首次提交。执行器已采用的模型或结束工具结果只做结算。"""
        delivery = turn.delivery
        head = self.head(turn)
        existing = self._db.execute(
            """SELECT 1 FROM agent_events e JOIN messages m ON m.message_id=?
               LEFT JOIN action_model_replies r ON r.node_id=e.node_id
               LEFT JOIN managed_tool_calls c ON c.turn_id=e.turn_id AND c.call_id=e.call_id
               WHERE e.node_id=? AND e.turn_id=? AND (
                   (e.kind='model_replied' AND r.text=m.text)
                   OR (e.kind='tool_returned' AND c.result ->> 'response'=m.text)
               )""",
            (reply_id, head, turn.turn_id),
        ).fetchone()
        if existing:
            return
        self.nodes.append(
            delivery.agent_id,
            delivery.branch_id,
            head,
            "reply_adopted",
            turn_id=turn.turn_id,
            instance_id=delivery.instance_id,
            generation=delivery.execution_generation,
            call_id=reply_id,
        )

    def reserve_main(self, agent_id: str) -> str:
        """在调用者的事务内取得或分配Agent 主分支地址，保留起点的按需创建。"""
        return reserve_main(self._db, agent_id)

    def head(self, turn: TurnRecord) -> str:
        """读取已建立轮次的分支头，用作下一次提交的前置条件。"""
        head = self._branch(turn.delivery.agent_id, turn.delivery.branch_id).head_node_id
        if head is None:
            raise CoreError("BRANCH_HEAD_CONFLICT", "轮次所属分支缺少链头")
        return head

    def default_branch(self, agent_id: str) -> ActionBranch:
        """读取 Agent 创建时已经建立的主分支和当前头。"""
        require_live_agent(self._db, agent_id)
        row = self._db.execute(
            f"SELECT {_BRANCH_FIELDS} FROM action_chain_branches b "
            "WHERE b.agent_id = ? AND b.name = 'main' AND b.head_node_id IS NOT NULL",
            (agent_id,),
        ).fetchone()
        if row is None:
            raise CoreError("BRANCH_NOT_FOUND", "Agent 尚无默认分支")
        return _branch_record(row)

    def ensure_main(self, agent_id: str) -> tuple[str, str]:
        """在调用者的事务内取得或建立Agent 的主分支和根。"""
        branch_id = self.reserve_main(agent_id)
        head = self._branch(agent_id, branch_id).head_node_id
        if head is None:
            head = self.nodes.append(agent_id, branch_id, None, "root")
        self.configurations.current(branch_id, agent_id, head)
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
        """核验实例、领取及预期链头，返回提交后的分支头。"""
        return self.nodes.step(
            claim,
            kind,
            call_id=call_id,
            tool_name=tool_name,
            error_code=error_code,
            expected_head=expected_head,
        )


def _branch_record(row: sqlite3.Row) -> ActionBranch:
    return ActionBranch(
        row["branch_id"],
        row["agent_id"],
        row["name"],
        row["head_node_id"],
        bool(row["archived"]),
        bool(row["is_main"]),
    )


def _activity_cursor(value: str, order: str) -> tuple[str | None, str]:
    try:
        if not isinstance(value, str) or len(value) > 160:
            raise ValueError
        cursor_order, at, branch_id = json.loads(value)
        if cursor_order != order or (at is not None and (not isinstance(at, str) or len(at) > 32)):
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise CoreError("INVALID_ARGUMENT", "分支活动游标无效") from exc
    identifier(branch_id, "分支标识")
    return at, branch_id
