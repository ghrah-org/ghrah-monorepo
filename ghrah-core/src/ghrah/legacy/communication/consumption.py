"""按分支、来源和用途选择补充投递，在模型请求事务内确认采用。"""

import sqlite3

from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.communication.queries import TURN_VIEW, delivery_view, read_delivery
from ghrah.legacy.communication.records import DeliveryClaim, DeliveryView, TurnRecord
from ghrah.legacy.communication.turn_control import require_claim, require_head
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import write_scope


def candidates(db: sqlite3.Connection, turn: TurnRecord) -> tuple[DeliveryView, ...]:
    """普通补充只能取连续队首。指定轮次的资料不参与独立任务的排队。"""
    rows = db.execute(
        TURN_VIEW
        + """
        WHERE d.branch_id=? AND d.state='pending'
          AND (d.target_turn_id=? OR (d.purpose='supplement' AND d.sequence < COALESCE((
              SELECT min(sequence) FROM deliveries
              WHERE branch_id=? AND state='pending' AND purpose='task'
          ),9223372036854775807)))
        ORDER BY d.sequence""",
        (turn.delivery.branch_id, turn.turn_id, turn.delivery.branch_id),
    )
    items = []
    blocked = False
    for row in rows:
        item = delivery_view(row)
        # 附件投递需要独占槽位，共享领取不能绕过准入条件。
        eligible = item.message.room == turn.message.room and (
            turn.delivery.exclusive or all(block.type == "text" for block in item.message.blocks)
        )
        if item.delivery.purpose == "supplement":
            blocked = blocked or not eligible
            if blocked:
                continue
        if eligible:
            items.append(item)
    return tuple(items)


def consume(
    db: sqlite3.Connection,
    chains: ActionChains,
    claim: DeliveryClaim,
    delivery_ids: tuple[str, ...],
    iteration: int,
    expected_head: str,
) -> str:
    """原子确认选中的有序前缀。同一批次重试不再追加节点。"""
    if type(iteration) is not int or not 0 <= iteration < 2**63 or not expected_head:
        raise CoreError("INVALID_ARGUMENT", "补充投递需要有效的迭代与分支头")
    with write_scope(db):
        turn = require_claim(db, claim)
        active = turn.delivery
        if active.pause_mode:
            raise CoreError("STALE_DELIVERY", "暂停期间不能采用补充")
        selected = [read_delivery(db, active.agent_id, key) for key in delivery_ids]
        if selected and all(
            item.turn_id == turn.turn_id
            and item.delivery.position
            and item.delivery.iteration == iteration
            for item in selected
        ):
            positions = [item.delivery.position for item in selected]
            if positions == sorted(set(positions)):
                return chains.head(turn)
        require_head(db, active.branch_id, expected_head)
        if not selected:
            return expected_head
        if tuple(selected) != candidates(db, turn)[: len(selected)]:
            raise CoreError("STALE_DELIVERY", "补充不属于当前轮次或投递顺序已改变")
        position, previous = db.execute(
            """SELECT position,iteration FROM delivery_consumptions
               WHERE turn_id=? ORDER BY position DESC LIMIT 1""",
            (turn.turn_id,),
        ).fetchone()
        if iteration < previous:
            raise CoreError("STALE_DELIVERY", "不能向已过去的迭代追加消息")
        head = expected_head
        for key in delivery_ids:
            position += 1
            db.execute(
                "INSERT INTO delivery_consumptions VALUES (?, ?, ?, ?)",
                (key, turn.turn_id, iteration, position),
            )
            db.execute(
                """UPDATE deliveries SET state='completed',instance_id=?,execution_generation=?,
                    started_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                    finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                    WHERE delivery_id=? AND state='pending'""",
                (active.instance_id, active.execution_generation, key),
            )
            head = chains.nodes.append(
                active.agent_id,
                active.branch_id,
                head,
                "message_adopted",
                turn_id=turn.turn_id,
                instance_id=active.instance_id,
                generation=active.execution_generation,
            )
        return head
