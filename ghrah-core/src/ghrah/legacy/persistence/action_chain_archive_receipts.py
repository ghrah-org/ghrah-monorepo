"""保留可在封存后按分支前缀统计的模型用量回执位置。"""

import sqlite3
from collections.abc import Iterable

from ghrah.legacy.persistence.action_chain_record import ActionNode

ARCHIVE_MODEL_RECEIPTS_SCHEMA = (
    """
    CREATE TABLE action_archive_model_receipts (
        sequence INTEGER PRIMARY KEY,
        branch_id TEXT NOT NULL REFERENCES action_chain_branches(branch_id),
        turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        call_id TEXT NOT NULL REFERENCES model_usage(call_id)
    )
    """,
    """CREATE INDEX action_archive_model_receipts_branch
       ON action_archive_model_receipts(branch_id, sequence)""",
)


def publish_model_receipts(db: sqlite3.Connection, nodes: Iterable[ActionNode]) -> None:
    """在冷节点发布事务中投影有计量账本的模型回执。"""
    db.executemany(
        """INSERT INTO action_archive_model_receipts
           SELECT ?, ?, ?, call_id FROM model_usage
           WHERE call_id = ? AND turn_id = ? AND purpose = 'dialogue'""",
        (
            (node.sequence, node.branch_id, node.turn_id, node.call_id, node.turn_id)
            for node in nodes
            if node.kind == "model_replied"
        ),
    )
