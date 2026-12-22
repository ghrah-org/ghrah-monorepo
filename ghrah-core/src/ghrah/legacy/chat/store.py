"""SQLite 内的单会话受理、轮次与回复权威。"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.submission import (
    Acceptance,
    InputError,
    Submission,
)
from ghrah.legacy.persistence.database import (
    APPLICATION_ID,
    lock_database,
    transaction,
)

PAGE_BYTES = 40000

SCHEMA = """
CREATE TABLE turns (
    sequence INTEGER PRIMARY KEY,
    turn_id TEXT NOT NULL UNIQUE,
    message_id TEXT NOT NULL UNIQUE,
    client_request_id TEXT NOT NULL UNIQUE,
    text TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('queued','running','completed','failed','interrupted')),
    reply_id TEXT UNIQUE,
    reply TEXT,
    error TEXT,
    CHECK ((state = 'completed') = (reply_id IS NOT NULL AND reply IS NOT NULL))
);
"""


class ChatStore:
    """同一数据根由一个 Core 实例持有，SQLite 提供原子受理和终态。"""

    def __init__(self, database: Path) -> None:
        self._connection = sqlite3.connect(database, isolation_level=None, timeout=0.25)
        self._connection.row_factory = sqlite3.Row
        try:
            self._initialize()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """关闭当前 SQLite 连接。"""
        self._connection.close()

    def _initialize(self) -> None:
        connection = self._connection
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        owner = connection.execute("PRAGMA application_id").fetchone()[0]
        if (owner, version) == (0, 0) and connection.execute(
            "SELECT 1 FROM sqlite_schema LIMIT 1"
        ).fetchone() is None:
            with transaction(connection):
                connection.execute(SCHEMA)
                connection.execute("CREATE INDEX turn_state_sequence ON turns (state, sequence)")
                connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                connection.execute("PRAGMA user_version = 1")
        elif (owner, version) != (APPLICATION_ID, 1):
            raise ValueError("聊天数据库版本不兼容")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
        self.interrupt()

    def accept(self, submission: Submission) -> Acceptance:
        """原子记录文本和待执行轮次，并按请求编号去重。"""
        with transaction(self._connection) as db:
            previous = db.execute(
                "SELECT * FROM turns WHERE client_request_id = ?", (submission.client_request_id,)
            ).fetchone()
            if previous is not None:
                if previous["text"] != submission.text:
                    raise InputError("IDEMPOTENCY_CONFLICT", "该请求编号已用于另一条消息")
                return Acceptance(
                    previous["turn_id"],
                    previous["message_id"],
                    submission.client_request_id,
                    previous["state"],
                    False,
                )
            turn, message = uuid4().hex, uuid4().hex
            db.execute(
                "INSERT INTO turns (turn_id, message_id, client_request_id, text, state) "
                "VALUES (?, ?, ?, ?, 'queued')",
                (turn, message, submission.client_request_id, submission.text),
            )
            return Acceptance(turn, message, submission.client_request_id, "queued", True)

    def claim(self) -> sqlite3.Row | None:
        """按持久受理顺序领取一个轮次。"""
        with transaction(self._connection) as db:
            row = db.execute(
                "SELECT * FROM turns WHERE state = 'queued' ORDER BY sequence LIMIT 1"
            ).fetchone()
            if row is not None:
                db.execute(
                    "UPDATE turns SET state = 'running' WHERE sequence = ?", (row["sequence"],)
                )
            return row

    def settle(self, turn_id: str, *, reply: str | None = None, error: str | None = None) -> None:
        """在一个 SQLite 更新中提交回复与终态。"""
        state = "completed" if reply is not None else "failed"
        result = self._connection.execute(
            "UPDATE turns SET state = ?, reply_id = ?, reply = ?, error = ? "
            "WHERE turn_id = ? AND state = 'running'",
            (state, uuid4().hex if reply is not None else None, reply, error, turn_id),
        )
        if result.rowcount != 1:
            raise RuntimeError("轮次已失去结算资格")

    def interrupt(self) -> None:
        """为持有者离开时运行中的轮次记中断，保留未领取的输入。"""
        self._connection.execute(
            "UPDATE turns SET state = 'interrupted', error = 'TURN_INTERRUPTED' "
            "WHERE state = 'running'"
        )

    def context(self, before: int) -> tuple[Message, ...]:
        """按顺序恢复当前轮次之前的已完成问答。"""
        rows = self._connection.execute(
            "SELECT text, reply FROM turns WHERE state = 'completed' AND sequence < ? "
            "ORDER BY sequence",
            (before,),
        )
        return tuple(
            message
            for row in rows
            for message in (Message("user", row["text"]), Message("assistant", row["reply"]))
        )

    def activity(self) -> dict[str, int]:
        """读取准备执行和正在执行的轮次数。"""
        rows = self._connection.execute(
            "SELECT state, count(*) FROM turns WHERE state IN ('queued', 'running') GROUP BY state"
        )
        return {"queued": 0, "running": 0} | dict(rows)

    def recent(self) -> dict:
        """按 UTF-8 JSON 体积限制最近会话快照。"""
        turns = []
        remaining = PAGE_BYTES
        for row in self._connection.execute("SELECT * FROM turns ORDER BY sequence DESC LIMIT 31"):
            item = dict(row)
            del item["sequence"]
            item["reply_to"] = item["message_id"] if item["reply_id"] else None
            size = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
            if len(turns) >= 30 or size > remaining:
                return {"turns": turns[::-1], "has_more": True}
            remaining -= size
            turns.append(item)
        return {"turns": turns[::-1], "has_more": False}


@contextmanager
def open_store(database: Path) -> Iterator[ChatStore]:
    """在专用数据根持有进程锁，退出后释放锁和 SQLite。"""
    with lock_database(database) as path:
        store = ChatStore(path)
        try:
            yield store
        finally:
            store.close()
