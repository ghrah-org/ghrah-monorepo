"""ActionChain 节点存取与按原分支父边寻址。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from typing import TYPE_CHECKING, Literal

from ghrah.errors import CoreError

from .action_chain_archive_wire import ArchiveError
from .action_chain_archives import ActionArchives
from .action_chain_record import ActionNode as ActionNode
from .database import read_snapshot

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
_PREFIX_PARENT = """SELECT parent_node_id FROM (
    SELECT * FROM (
        SELECT sequence, parent_node_id FROM action_chain_nodes
        WHERE branch_id = ? ORDER BY sequence LIMIT 1
    )
    UNION ALL
    SELECT * FROM (
        SELECT first_sequence, parent_node_id FROM action_archive_blocks
        WHERE agent_id = (SELECT agent_id FROM sessions WHERE session_id = ?)
          AND branch_id = ? ORDER BY first_sequence LIMIT 1
    )
) ORDER BY sequence LIMIT 1"""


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
        self.archives = ActionArchives(db)

    def node(self, session_id: str, node_id: str) -> ActionNode | None:
        """按原会话和节点 ID 点查。"""
        with read_snapshot(self._db):
            row = self._db.execute(
                "SELECT * FROM action_chain_nodes WHERE session_id = ? AND node_id = ?",
                (session_id, node_id),
            ).fetchone()
            if row is not None:
                return ActionNode(**row)
            try:
                return self.archives.node(session_id, node_id)
            except ArchiveError as exc:
                raise CoreError("ACTION_CHAIN_ARCHIVE_UNAVAILABLE", str(exc)) from exc

    def _walk(self, session_id: str, head: str | None) -> Iterator[ActionNode]:
        while head is not None:
            rows = self._db.execute(
                ANCESTORS
                + """, page AS MATERIALIZED (
                    SELECT node_id, sequence FROM ancestors WHERE session_id=? LIMIT 64
                )
                SELECT n.* FROM page p JOIN action_chain_nodes n USING (node_id)
                ORDER BY p.sequence DESC""",
                (head, session_id),
            ).fetchall()
            nodes = tuple(ActionNode(**row) for row in rows)
            if not nodes:
                try:
                    nodes = self.archives.path(session_id, head, 64)
                except ArchiveError as exc:
                    raise CoreError("ACTION_CHAIN_ARCHIVE_UNAVAILABLE", str(exc)) from exc
            if not nodes:
                raise CoreError("ACTION_CHAIN_CORRUPT", f"ActionChain 父节点 {head} 缺失")
            yield from nodes
            head = nodes[-1].parent_node_id

    def prefix_heads(self, session_id: str, head: str | None) -> dict[str, ActionNode]:
        """沿派生点跳到来源分支，返回每条可见分支的最后一个节点。"""
        prefixes = {}
        with read_snapshot(self._db):
            while head is not None:
                node = self.node(session_id, head)
                if node is None or node.branch_id in prefixes:
                    raise CoreError("ACTION_CHAIN_CORRUPT", f"ActionChain 派生引用 {head} 无效")
                prefixes[node.branch_id] = node
                # 分支内的节点只沿当前 Head 追加，最早节点的父边指向派生点。
                (head,) = self._db.execute(
                    _PREFIX_PARENT, (node.branch_id, session_id, node.branch_id)
                ).fetchone()
        return prefixes

    def prefix_delivery_bounds(self, prefixes: dict[str, ActionNode], upper: int) -> dict[str, int]:
        """把可见前缀换算成各分支完整轮次的投递序号上界。"""
        bounds = {}
        with read_snapshot(self._db):
            for branch_id, head in prefixes.items():
                node = self._prefix_last_turn(head)
                if node is None:
                    continue
                (sequence,) = self._db.execute(
                    """SELECT d.sequence FROM turns t JOIN deliveries d USING (delivery_id)
                       WHERE t.turn_id = ?""",
                    (node.turn_id,),
                ).fetchone()
                # 分支按投递顺序执行，轮次中途的派生点只继承更早的完整轮次。
                bounds[branch_id] = min(upper, sequence - (node.kind != "turn_completed"))
        return bounds

    def _prefix_last_turn(self, head: ActionNode) -> ActionNode | None:
        if head.turn_id is not None:
            return head
        for node in self._walk(head.session_id, head.parent_node_id):
            if node.branch_id != head.branch_id:
                break
            if node.turn_id is not None:
                return node
        return None

    def history(
        self,
        session_id: str,
        branch_id: str,
        head: str | None,
        *,
        main: bool,
        before: int | None,
        limit: int,
    ) -> tuple[ActionNode, ...]:
        """以原序号为排他上界，读取选定分支的可见历史。"""
        upper = _LAST_SEQUENCE if before is None else before - 1
        with read_snapshot(self._db):
            if self.archives.has_session(session_id):
                nodes = []
                for node in self._walk(session_id, head):
                    if node.sequence <= upper:
                        nodes.append(node)
                        if len(nodes) == limit:
                            break
                return tuple(nodes)
            return self._hot_history(branch_id, head, main=main, upper=upper, limit=limit)

    def _hot_history(self, branch_id, head, *, main, upper, limit):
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

    def includes(self, session_id: str, head: str | None, node_id: str) -> bool:
        """检查节点是否属于从所选链头可达的父链。"""
        with read_snapshot(self._db):
            if self.archives.has_session(session_id):
                node = self.node(session_id, node_id)
                if node is None:
                    return False
                prefix = self.prefix_heads(session_id, head).get(node.branch_id)
                return prefix is not None and node.sequence <= prefix.sequence
            return (
                self._db.execute(
                    ANCESTORS + "SELECT 1 FROM ancestors WHERE node_id = ? LIMIT 1", (head, node_id)
                ).fetchone()
                is not None
            )

    def ancestors(self, session_id: str, head: str | None) -> Iterator[ActionNode]:
        """沿指定节点逐页读取冷热父边，调用方在同一事务中消费。"""
        return self._walk(session_id, head)

    def lineage(
        self, session_id: str, head: str | None, *, kinds: tuple[str, ...]
    ) -> tuple[str, tuple[str | None, ...]]:
        """提供配置、摘要或已完成轮次的祖先投影，热库沿用 SQL 快路径。"""
        with read_snapshot(self._db):
            if not self.archives.has_session(session_id):
                return ANCESTORS, (head,)
            rows = [
                (node.node_id, node.session_id, node.sequence, node.kind, node.turn_id)
                for node in self._walk(session_id, head)
                if node.kind in kinds
            ]
        return (
            """WITH ancestors(node_id, session_id, sequence, kind, turn_id) AS (
            SELECT value ->> 0, value ->> 1, value ->> 2, value ->> 3, value ->> 4
            FROM json_each(?)
        ) """,
            (json.dumps(rows, separators=(",", ":")),),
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
        call_id: str | None = None,
    ) -> str:
        """在当前 SQL 写入中追加根、配置、摘要或轮次起点。"""
        (row,) = self._db.execute(
            f"""INSERT INTO action_chain_nodes (
                   node_id, session_id, branch_id, parent_node_id, kind, turn_id, instance_id,
                   execution_generation, call_id
               ) VALUES ({_NEXT_NODE_ID}, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING node_id""",
            (session_id, branch_id, parent, kind, turn_id, instance_id, generation, call_id),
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
