"""记录 Room 历史所需的消息关联与归档位置。"""

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from ghrah.legacy.communication.records import MessageBatchReceipt, RoomAddress
from ghrah.legacy.communication.submission import InputError
from ghrah.legacy.persistence.database import transaction

ROOM_HISTORY_SCHEMA = (
    """
    CREATE TABLE room_message_links (
        message_id TEXT PRIMARY KEY REFERENCES messages(message_id),
        project_id TEXT NOT NULL,
        room_id TEXT NOT NULL
    )
    """,
    "CREATE INDEX room_message_scope ON room_message_links(project_id, room_id)",
    """
    CREATE TABLE room_history_archives (
        project_id TEXT NOT NULL,
        room_id TEXT NOT NULL,
        through_sequence INTEGER NOT NULL CHECK (through_sequence >= 0),
        PRIMARY KEY (project_id, room_id)
    )
    """,
)

_RECENT_ROUNDS = 10
_RETENTION = timedelta(days=30)


def link_message(
    db: sqlite3.Connection, receipt: MessageBatchReceipt, room: RoomAddress | None
) -> MessageBatchReceipt:
    """在原投递事务内固定历史来源，重试不得把已有消息挂到其他 Room。"""
    message = receipt.message
    if not receipt.created:
        if message.room != room:
            raise InputError("IDEMPOTENCY_CONFLICT", "该请求编号已用于另一条消息")
        return receipt
    if room is None:
        return receipt
    db.execute(
        "INSERT INTO room_message_links (message_id, project_id, room_id) VALUES (?, ?, ?)",
        (message.message_id, room.project_id, room.room_id),
    )
    linked = replace(message, room=room)
    return MessageBatchReceipt(
        linked, tuple(replace(t, message=linked) for t in receipt.deliveries), True
    )


def history_bounds(db: sqlite3.Connection, room: RoomAddress) -> tuple[int, int]:
    """返回当前归档位置和手动归档可到达的位置。"""
    cutoff = (datetime.now(UTC) - _RETENTION).isoformat()
    current, manual, automatic = db.execute(
        """
        WITH batches AS (
            SELECT MIN(d.sequence) AS first, MAX(d.sequence) AS last,
                   MAX(d.state IN ('pending', 'processing', 'paused', 'resume_queued')) AS active,
                   MAX(julianday(COALESCE(d.finished_at, d.submitted_at))) AS last_activity
            FROM room_message_links m JOIN deliveries d ON m.message_id = d.message_id
            WHERE m.project_id = :project AND m.room_id = :room
            GROUP BY d.message_id
        ), bounds AS (
            SELECT (SELECT MIN(first) FROM (
                        SELECT first FROM batches ORDER BY last DESC LIMIT :rounds
                    )) AS recent_floor,
                   MIN(CASE WHEN active THEN first END) AS active_floor,
                   MIN(CASE WHEN last_activity IS NULL OR last_activity >= julianday(:cutoff)
                            THEN first END) AS age_floor
            FROM batches
        ), candidates AS (
            SELECT last FROM batches, bounds
            WHERE last < recent_floor AND (active_floor IS NULL OR last < active_floor)
        )
        SELECT COALESCE((SELECT through_sequence FROM room_history_archives
                        WHERE project_id = :project AND room_id = :room), 0),
               COALESCE(MAX(last), 0),
               COALESCE(MAX(CASE WHEN age_floor IS NULL OR last < age_floor THEN last END), 0)
        FROM candidates, bounds
        """,
        {
            "project": room.project_id,
            "room": room.room_id,
            "rounds": _RECENT_ROUNDS,
            "cutoff": cutoff,
        },
    ).fetchone()
    return max(current, automatic), manual


def archive_history(db: sqlite3.Connection, room: RoomAddress) -> bool:
    """原子推进归档位置，返回是否有新增归档。"""
    with transaction(db):
        current, target = history_bounds(db, room)
        if target > current:
            db.execute(
                """
                INSERT INTO room_history_archives VALUES (?, ?, ?)
                ON CONFLICT(project_id, room_id) DO UPDATE SET through_sequence =
                    MAX(through_sequence, excluded.through_sequence)
                """,
                (room.project_id, room.room_id, target),
            )
    return target > current
