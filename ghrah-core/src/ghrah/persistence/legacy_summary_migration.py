"""将兼容 Session 的摘要挂到已存在的历史节点。"""

import sqlite3


def anchor_session_summaries(
    db: sqlite3.Connection, session_id: str | None = None, *, archived: bool = False
) -> None:
    """按原可见范围保存摘要版本，保留分支头与暂停检查点。"""
    terminals = "SELECT turn_id, node_id FROM action_chain_nodes WHERE kind = 'turn_completed'"
    if archived:
        terminals += " UNION ALL SELECT turn_id, node_id FROM action_archive_turn_ends"
    db.execute(
        f"""
        INSERT INTO branch_summary_versions (
            node_id, session_id, project_id, room_id, first_turn_id, last_turn_id,
            through_sequence, summary
        )
        SELECT node.node_id, checkpoint.session_id, checkpoint.project_id, checkpoint.room_id,
               (
                   SELECT first_turn.turn_id
                   FROM deliveries first_delivery
                   JOIN turns first_turn ON first_turn.delivery_id = first_delivery.delivery_id
                   JOIN messages first_message
                     ON first_message.message_id = first_delivery.message_id
                   WHERE first_delivery.branch_id = branch.branch_id
                     AND first_delivery.sequence <= checkpoint.through_sequence
                     AND first_delivery.state = 'completed'
                     AND first_delivery.reply_message_id IS NOT NULL
                     AND first_message.project_id IS checkpoint.project_id
                     AND first_message.room_id IS checkpoint.room_id
                   ORDER BY first_delivery.sequence
                   LIMIT 1
               ),
               turn.turn_id, checkpoint.through_sequence, checkpoint.summary
        FROM context_checkpoints checkpoint
        JOIN action_chain_branches branch
          ON branch.session_id = checkpoint.session_id AND branch.name = 'main'
        JOIN deliveries delivery
          ON delivery.branch_id = branch.branch_id
         AND delivery.sequence = checkpoint.through_sequence
        JOIN messages message ON message.message_id = delivery.message_id
        JOIN turns turn ON turn.delivery_id = delivery.delivery_id
        JOIN ({terminals}) node ON node.turn_id = turn.turn_id
        WHERE (? IS NULL OR checkpoint.session_id = ?)
          AND delivery.state = 'completed' AND delivery.reply_message_id IS NOT NULL
          AND message.project_id IS checkpoint.project_id AND message.room_id IS checkpoint.room_id
        ON CONFLICT (node_id) DO NOTHING
        """,
        (session_id, session_id),
    )
