"""在一次 SQLite 读快照内按历史上界取事实，复用原有冷热节点和上下文读取。"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from ghrah.legacy.agents.entity.branch_configuration import ConfigurationSnapshot
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.agent_state import Context, context_at
from ghrah.legacy.agents.service.branch_configuration import BranchConfigurations
from ghrah.legacy.agents.service.chain_records import ActionNode, AgentEvent
from ghrah.legacy.agents.service.history.ports import HistoryReader
from ghrah.legacy.agents.service.history.records import (
    Attempt,
    Consumption,
    InputWait,
    IterationIndex,
    IterationInput,
    Progress,
    ToolCallFact,
)
from ghrah.legacy.communication.queries import read_turn
from ghrah.legacy.communication.records import TurnRecord
from ghrah.legacy.errors import CoreError

from .action_chain_nodes import ActionNodes
from .agent_events import branch_cutoff
from .database import read_snapshot
from .payload_files import PayloadFiles, saved_limit


class SQLiteHistory:
    """复用调用方事务，查询过程中不提交写入或登记恢复任务。"""

    def __init__(self, db: sqlite3.Connection, nodes: ActionNodes) -> None:
        self._db = db
        self._reader = SQLiteHistoryReader(db, nodes)

    @contextmanager
    def snapshot(self) -> Iterator[HistoryReader]:
        """把底层读取失败转换为历史查询错误。"""
        try:
            with read_snapshot(self._db):
                yield self._reader
        except sqlite3.Error as exc:
            raise CoreError("HISTORY_UNAVAILABLE", "历史记录无法读取") from exc


class SQLitePayloads:
    """分支正文单独装配，不扩充历史快照的读取权限。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def saved_limit(self, turn_id: str, step: int) -> int | None:
        """取受管工具发起时的预算。"""
        try:
            return saved_limit(self._db, turn_id, step)
        except sqlite3.Error as exc:
            raise CoreError("PAYLOAD_UNAVAILABLE", "正文读取预算不可用") from exc

    def page(
        self,
        agent_id: str,
        branch_id: str,
        file_ref: str,
        offset: int,
        limit: int,
        budget: int | None,
    ) -> dict:
        """按受信分支读取正文。"""
        return PayloadFiles(self._db, agent_id, branch_id).page(
            file_ref, offset, limit, budget=budget
        )


class SQLiteHistoryReader:
    """所有查询均使用装配时指定的连接，不暴露写入接口。"""

    def __init__(self, db: sqlite3.Connection, nodes: ActionNodes) -> None:
        self._db = db
        self._nodes = nodes

    def latest(self, agent_id: str) -> int:
        """读取该 Agent 的末位置。"""
        return self._db.execute(
            "SELECT coalesce(max(position),0) FROM agent_events WHERE agent_id=?", (agent_id,)
        ).fetchone()[0]

    def ends_batch(self, agent_id: str, position: int) -> bool:
        """同批次中没有同一 Agent 的后续事件才是提交边界。"""
        return (
            self._db.execute(
                """SELECT 1 FROM agent_events e
                   WHERE e.agent_id=? AND e.position=? AND NOT EXISTS (
                       SELECT 1 FROM agent_events later WHERE later.batch_id=e.batch_id
                       AND later.agent_id=e.agent_id AND later.position>e.position)""",
                (agent_id, position),
            ).fetchone()
            is not None
        )

    def events(self, agent_id: str, after: int, through: int, limit: int) -> tuple[AgentEvent, ...]:
        """复用有界事件读取。"""
        return self._nodes.events.history(agent_id, after=after, through=through, limit=limit)

    def head(self, agent_id: str, branch_id: str, through: int) -> str | None:
        """从采用事件或分支创建事件还原链头。"""
        row = self._db.execute(
            """SELECT coalesce(node_id,base_node_id) FROM agent_events
            WHERE agent_id=? AND branch_id=? AND position<=?
            AND (node_id IS NOT NULL OR kind='branch_created') ORDER BY position DESC LIMIT 1""",
            (agent_id, branch_id, through),
        ).fetchone()
        return row[0] if row else None

    def includes(self, agent_id: str, head: str, node_id: str) -> bool:
        """检查冷热父链可达性。"""
        return self._nodes.includes(agent_id, head, node_id)

    def node(self, agent_id: str, node_id: str) -> ActionNode | None:
        """按身份取热表或归档记录。"""
        return self._nodes.node(agent_id, node_id)

    def configuration(self, branch_id: str, agent_id: str, node_id: str) -> ConfigurationSnapshot:
        """只读取节点引用的配置版本。"""
        return BranchConfigurations(self._db).at_node(branch_id, agent_id, node_id)

    def context(self, agent_id: str, node_id: str) -> Context:
        """复用摘要与正文的历史解码。"""
        return context_at(self._db, agent_id, node_id)

    def prefix(self, agent_id: str, head: str, source: str) -> ActionNode | None:
        """读取来源分支的可见前缀。"""
        return self._nodes.prefix_heads(agent_id, head).get(source)

    def fork_cutoff(self, branch_id: str, source: str) -> int:
        """沿分支创建记录读取分叉位置。"""
        return branch_cutoff(self._db, branch_id, source)

    def position(self, event_id: str) -> int | None:
        """读取事件标识对应的位置。"""
        row = self._db.execute(
            "SELECT position FROM agent_events WHERE event_id=?", (event_id,)
        ).fetchone()
        return row[0] if row else None

    def turn(self, agent_id: str, turn_id: str) -> TurnRecord:
        """按 Agent 读取轮次来源。"""
        return read_turn(self._db, agent_id, turn_id)

    def started(self, turn_id: str, through: int) -> bool:
        """检查是否已登记起点。"""
        return (
            self._db.execute(
                """SELECT 1 FROM agent_events
                   WHERE turn_id=? AND kind='turn_started' AND position<=?""",
                (turn_id, through),
            ).fetchone()
            is not None
        )

    def terminal(self, agent_id: str, turn_id: str, through: int) -> ActionNode | None:
        """解析结算事件的基点。"""
        row = self._db.execute(
            "SELECT base_node_id FROM turn_ends WHERE turn_id=? AND position<=?",
            (turn_id, through),
        ).fetchone()
        return self.node(agent_id, row[0]) if row and row[0] else None

    def progress(self, turn_id: str, through: int) -> Progress | None:
        """返回可见范围内最后一次控制或结算记录。"""
        row = self._db.execute(
            """SELECT kind,error_code,execution_generation,position
            FROM agent_events WHERE turn_id=? AND position<=? AND kind IN
            ('turn_started','turn_resumed','turn_resume_queued','turn_paused',
             'turn_completed','turn_failed','turn_interrupted')
            ORDER BY position DESC LIMIT 1""",
            (turn_id, through),
        ).fetchone()
        return Progress(**row) if row else None

    def iterations(self, turn_id: str, through: int) -> tuple[IterationIndex, ...]:
        """按迭代统计可见尝试。"""
        rows = self._db.execute(
            """SELECT i.iteration,i.request_id,i.state_node_id,count(*) AS attempts
            FROM model_iterations i JOIN model_attempts a USING(request_id)
            JOIN agent_events e ON e.turn_id=i.turn_id AND e.call_id=a.call_id
            WHERE e.kind='model_requested' AND i.turn_id=? AND e.position<=?
            GROUP BY i.iteration ORDER BY i.iteration""",
            (turn_id, through),
        )
        return tuple(IterationIndex(**row) for row in rows)

    def consumptions(self, turn_id: str, through: int) -> tuple[Consumption, ...]:
        """按消费位置查找所采用消息和来源。"""
        rows = self._db.execute(
            """SELECT c.position,c.iteration,c.delivery_id,d.message_id,d.purpose,
                   e.node_id,e.event_id,b.turn_id AS source_turn_id,b.model_step,
                   b.position AS tool_position,
                   b.task_id,b.result_ref
            FROM delivery_consumptions c JOIN deliveries d USING(delivery_id)
            JOIN agent_events e ON e.delivery_id=c.delivery_id AND e.kind='message_adopted'
            LEFT JOIN background_results b USING(delivery_id)
            WHERE c.turn_id=? AND e.position<=? ORDER BY c.position""",
            (turn_id, through),
        )
        return tuple(Consumption(**row) for row in rows)

    def waits(self, turn_id: str, through: int) -> tuple[InputWait, ...]:
        """逐项读取最后的人工输入事件。"""
        rows = self._db.execute(
            """SELECT h.request_id,h.kind,h.model_step,h.position,c.call_id,
                   substr(e.kind,7) AS status,e.position AS event_position
            FROM human_input_requests h JOIN managed_tool_calls c USING(turn_id,model_step,position)
            JOIN agent_events e ON e.turn_id=c.turn_id AND e.call_id=c.call_id
            WHERE h.turn_id=? AND e.position=(SELECT max(pos.position) FROM agent_events pos
                WHERE pos.turn_id=c.turn_id AND pos.call_id=c.call_id
                AND pos.kind GLOB 'input_*' AND pos.position<=?) ORDER BY e.position""",
            (turn_id, through),
        )
        return tuple(InputWait(**row) for row in rows)

    def attempts(self, turn_id: str, iteration: int, through: int) -> tuple[Attempt, ...]:
        """只联接截止前已经收存的回执。"""
        rows = self._db.execute(
            """SELECT a.call_id,a.instance_id,a.generation,q.position,
                   sent.position AS dispatched, stopped.position AS interrupted,
                   got.position AS received, done.position AS resolved,done.node_id,
                   done.error_code, r.payload AS receipt
            FROM model_attempts a JOIN model_iterations i USING(request_id)
            JOIN agent_events q ON q.turn_id=i.turn_id AND q.call_id=a.call_id
                AND q.kind='model_requested'
            LEFT JOIN agent_events sent ON sent.turn_id=i.turn_id AND sent.call_id=a.call_id
                AND sent.kind='model_dispatched' AND sent.position<=:cut
            LEFT JOIN agent_events stopped ON stopped.turn_id=i.turn_id
                AND stopped.call_id=a.call_id
                AND stopped.kind='model_interrupted' AND stopped.position<=:cut
            LEFT JOIN agent_events got ON got.turn_id=i.turn_id AND got.call_id=a.call_id
                AND got.kind='model_received' AND got.position<=:cut
            LEFT JOIN agent_events done ON done.turn_id=i.turn_id AND done.call_id=a.call_id
                AND done.kind='model_replied' AND done.position<=:cut
            LEFT JOIN model_receipts r ON r.call_id=got.call_id
            WHERE i.turn_id=:turn AND i.iteration=:iteration AND q.position<=:cut
            ORDER BY q.position""",
            {"turn": turn_id, "iteration": iteration, "cut": through},
        )
        return tuple(Attempt(**_decoded(row, "receipt")) for row in rows)

    def inputs(self, turn_id: str, iteration: int) -> IterationInput | None:
        """解码已保存的检查点和策略快照，不读取实时配置。"""
        row = self._db.execute(
            """SELECT i.request_id,i.base_node_id,i.state_node_id,i.checkpoint,i.managed,
                   i.delivery_cutoff,i.configuration_cutoff,i.delivery_ids,
                   s.configuration_node_id,s.policy
            FROM model_iterations i
            LEFT JOIN turn_tool_snapshots s USING(turn_id,iteration)
            WHERE turn_id=? AND iteration=?""",
            (turn_id, iteration),
        ).fetchone()
        if row is None:
            return None
        try:
            return IterationInput(
                request_id=row["request_id"],
                base_node_id=row["base_node_id"],
                state_node_id=row["state_node_id"],
                checkpoint=ExecutionCheckpoint.decode(row["checkpoint"]),
                managed=bool(row["managed"]),
                delivery_cutoff=row["delivery_cutoff"],
                configuration_cutoff=row["configuration_cutoff"],
                delivery_ids=tuple(json.loads(row["delivery_ids"])),
                configuration_node_id=row["configuration_node_id"],
                policy=TurnToolPolicy.model_validate_json(row["policy"]),
            )
        except (TypeError, ValueError, CoreError) as exc:
            raise CoreError("HISTORY_UNAVAILABLE", "原迭代的输入或工具快照缺失或无效") from exc

    def tools(self, turn_id: str, through: int, step: int | None) -> tuple[ToolCallFact, ...]:
        """按模型步骤和声明位置读取工具及其已发生的事件。"""
        rows = self._db.execute(
            """SELECT c.model_step,c.position,c.decision_node_id,c.call_id,c.tool_name,c.binding_id,
                c.tool_ref,c.target_ref,started.position AS dispatched,
                started.execution_generation AS generation,got.position AS received,
                done.position AS adopted,done.node_id,got.error_code,
                CASE WHEN got.position IS NOT NULL THEN c.effect_state END AS effect,
                CASE WHEN got.position IS NOT NULL THEN c.result END AS result
            FROM managed_tool_calls c JOIN agent_events model ON model.node_id=c.decision_node_id
            LEFT JOIN agent_events started ON started.turn_id=c.turn_id
                AND started.call_id=c.call_id
                AND started.kind='tool_requested' AND started.position<=:cut
            LEFT JOIN agent_events got ON got.turn_id=c.turn_id AND got.call_id=c.call_id
                AND got.kind='tool_received' AND got.position<=:cut
            LEFT JOIN agent_events done ON done.turn_id=c.turn_id AND done.call_id=c.call_id
                AND done.kind='tool_returned' AND done.position<=:cut
            WHERE c.turn_id=:turn AND model.position<=:cut AND (:step IS NULL OR c.model_step=:step)
            ORDER BY c.model_step,c.position""",
            {"turn": turn_id, "cut": through, "step": step},
        )
        return tuple(ToolCallFact(**_decoded(r, "tool_ref", "target_ref", "result")) for r in rows)


def _decoded(row: sqlite3.Row, *keys: str) -> dict:
    item = dict(row)
    for key in keys:
        if item[key] is not None:
            try:
                item[key] = json.loads(item[key])
            except (TypeError, ValueError) as exc:
                raise CoreError("HISTORY_UNAVAILABLE", "历史回执或工具记录无效") from exc
    return item
