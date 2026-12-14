"""按同一提交边界查询事件、历史状态、迭代和轮次。"""

import sqlite3
from dataclasses import asdict

from ghrah.agents.action_chain import ActionChains
from ghrah.agents.iteration_history import calls_at, iteration_at
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.errors import CoreError
from ghrah.persistence.payload_files import PayloadFiles, saved_limit
from ghrah.validation import identifier
from pydantic_core import to_jsonable_python


class AgentHistory:
    """读取原始事实，不调用模型、工具、宿主或实时配置解析器。"""

    def __init__(self, db: sqlite3.Connection, chains: ActionChains) -> None:
        self._db = db
        self._chains = chains

    def payload_page(
        self, address: ManagedCallAddress, *, file_ref: str, offset: int = 0, limit: int = 2048
    ) -> dict:
        """只使用已核定的调用身份解析当前分支文件。"""
        budget = saved_limit(self._db, address.turn_id, address.model_step)
        return PayloadFiles(self._db, address.agent_id, address.branch_id).page(
            file_ref, offset, limit, budget=budget
        )

    def _position(self, agent_id: str, through: int | None) -> int:
        identifier(agent_id, "Agent 标识")
        if through is None:
            return self._db.execute(
                "SELECT coalesce(max(position),0) FROM agent_events WHERE agent_id=?", (agent_id,)
            ).fetchone()[0]
        if type(through) is not int or not 0 <= through < 2**63:
            raise CoreError("INVALID_ARGUMENT", "日志截止位置无效")
        if (
            through
            and not self._db.execute(
                """SELECT 1 FROM agent_events e
              WHERE e.agent_id=? AND e.position=? AND NOT EXISTS (
              SELECT 1 FROM agent_events later WHERE later.batch_id=e.batch_id
              AND later.agent_id=e.agent_id AND later.position>e.position)""",
                (agent_id, through),
            ).fetchone()
        ):
            raise CoreError("INVALID_ARGUMENT", "截止位置必须是该 Agent 一次提交的末尾")
        return through

    def events(
        self, *, agent_id: str, through: int | None = None, after: int = 0, limit: int = 50
    ) -> dict:
        """按提交位置分页，续页沿用首次返回的 through。分页游标不代表提交边界。"""
        with self._chains.snapshot():
            end = self._position(agent_id, through)
            rows = self._chains.events.history(agent_id, after=after, through=end, limit=limit)
            return {
                "agent_id": agent_id,
                "through": end,
                "events": [asdict(row) for row in rows],
                "next_after": rows[-1].position if rows and rows[-1].position < end else None,
            }

    def _branch(self, agent_id: str, branch_id: str, through: int | None) -> dict:
        identifier(branch_id, "分支标识")
        end = self._position(agent_id, through)
        row = self._db.execute(
            """SELECT coalesce(node_id,base_node_id) FROM agent_events
            WHERE agent_id=? AND branch_id=? AND position<=?
            AND (node_id IS NOT NULL OR kind='branch_created') ORDER BY position DESC LIMIT 1""",
            (agent_id, branch_id, end),
        ).fetchone()
        if row is None or not row[0]:
            raise CoreError("BRANCH_NOT_FOUND", "该位置没有可读的分支头")
        return {
            "agent_id": agent_id,
            "branch_id": branch_id,
            "through": end,
            "head_node_id": row[0],
        }

    def state(
        self,
        *,
        agent_id: str,
        branch_id: str,
        node_id: str | None = None,
        through: int | None = None,
    ) -> dict:
        """还原节点的四项状态和配置来源。附件只保留历史引用。"""
        with self._chains.snapshot():
            scope = self._branch(agent_id, branch_id, through)
            head = scope["head_node_id"]
            if node_id is None:
                node_id = head
            identifier(node_id, "节点标识")
            if not self._chains.nodes.includes(agent_id, head, node_id):
                raise CoreError("NODE_NOT_FOUND", "节点不属于所选历史")
            node = self._chains.node(agent_id, node_id)
            snapshot = self._chains.configurations.at_node(branch_id, agent_id, node_id)
            state = self._chains.state_at(agent_id, node_id)
            return {
                **scope,
                "node": asdict(node),
                "configuration_node_id": snapshot.source_node_id,
                "state": to_jsonable_python(state),
                "attachments": "references_only",
            }

    def _scope(self, agent_id: str, branch_id: str, turn_id: str, through: int | None) -> dict:
        identifier(turn_id, "轮次标识")
        scope = self._branch(agent_id, branch_id, through)
        turn, cutoff, clipped = self._chains.inspection.scope(
            agent_id, branch_id, scope["head_node_id"], turn_id, through=scope["through"]
        )
        return {
            **scope,
            "turn_id": turn_id,
            "source_branch_id": turn.delivery.branch_id,
            "visible_through": cutoff,
            "clipped": clipped,
        }

    def iteration(
        self,
        *,
        agent_id: str,
        branch_id: str,
        turn_id: str,
        iteration: int,
        through: int | None = None,
    ) -> dict:
        """固定可见前缀，只返回原请求实际采用的输入和当时的执行进度。"""
        with self._chains.snapshot():
            scope = self._scope(agent_id, branch_id, turn_id, through)
            return {
                **scope,
                **iteration_at(
                    self._db, turn_id, iteration, scope["visible_through"], scope["clipped"]
                ),
            }

    def turn(
        self, *, agent_id: str, branch_id: str, turn_id: str, through: int | None = None
    ) -> dict:
        """按实际消费而非队列相邻关系汇总投递、逻辑请求、等待与结算。"""
        with self._chains.snapshot():
            scope = self._scope(agent_id, branch_id, turn_id, through)
            end = scope["visible_through"]
            last = self._db.execute(
                """SELECT kind,error_code,execution_generation,position
                FROM agent_events WHERE turn_id=? AND position<=? AND kind IN
                ('turn_started','turn_resumed','turn_resume_queued','turn_paused',
                 'turn_completed','turn_failed','turn_interrupted')
                ORDER BY position DESC LIMIT 1""",
                (turn_id, end),
            ).fetchone()
            status = last["kind"].removeprefix("turn_")
            if status in ("started", "resumed"):
                status = "processing"
            iterations = [
                dict(row)
                for row in self._db.execute(
                    """
                SELECT i.iteration,i.request_id,i.state_node_id,count(*) AS attempts
                FROM model_iterations i JOIN model_attempts a USING(request_id)
                JOIN agent_events e ON e.turn_id=i.turn_id AND e.call_id=a.call_id
                WHERE e.kind='model_requested' AND i.turn_id=? AND e.position<=?
                GROUP BY i.iteration ORDER BY i.iteration""",
                    (turn_id, end),
                )
            ]
            return {
                **scope,
                "state": "clipped" if scope["clipped"] else status,
                "progress": dict(last),
                "iterations": iterations,
                "consumptions": self._consumptions(turn_id, end),
                "waits": self._waits(turn_id, end),
                "tools": calls_at(self._db, turn_id, end, clipped=scope["clipped"]),
            }

    def _consumptions(self, turn_id: str, end: int) -> list[dict]:
        return [
            dict(row)
            for row in self._db.execute(
                """
            SELECT c.position,c.iteration,c.delivery_id,d.message_id,d.purpose,
                   e.node_id,e.event_id,b.turn_id AS source_turn_id,b.model_step,
                   b.position AS tool_position,
                   b.task_id,b.result_ref
            FROM delivery_consumptions c JOIN deliveries d USING(delivery_id)
            JOIN agent_events e ON e.delivery_id=c.delivery_id AND e.kind='message_adopted'
            LEFT JOIN background_results b USING(delivery_id)
            WHERE c.turn_id=? AND e.position<=? ORDER BY c.position""",
                (turn_id, end),
            )
        ]

    def _waits(self, turn_id: str, end: int) -> list[dict]:
        return [
            dict(row)
            for row in self._db.execute(
                """
            SELECT h.request_id,h.kind,h.model_step,h.position,c.call_id,
                   substr(e.kind,7) AS status,e.position AS event_position
            FROM human_input_requests h JOIN managed_tool_calls c USING(turn_id,model_step,position)
            JOIN agent_events e ON e.turn_id=c.turn_id AND e.call_id=c.call_id
            WHERE h.turn_id=? AND e.position=(SELECT max(pos.position) FROM agent_events pos
                WHERE pos.turn_id=c.turn_id AND pos.call_id=c.call_id
                AND pos.kind GLOB 'input_*' AND pos.position<=?) ORDER BY e.position""",
                (turn_id, end),
            )
        ]
