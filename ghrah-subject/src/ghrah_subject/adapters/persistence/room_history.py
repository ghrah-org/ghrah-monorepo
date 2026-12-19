"""Room 历史只读列与投递确认的条件写入。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ...entity.common import StorageError, SubjectError
from ...entity.room_origin import DeliveryOrigin
from ...storage import transaction

_ORIGIN = """SELECT r.project_id,t.room_id,t.agent_id,t.branch_id,t.message_id,
                    t.delivery_id,t.turn_id
             FROM room_turns t JOIN rooms r ON r.room_id=t.room_id
             JOIN project_agents a ON a.agent_id=t.agent_id AND a.project_id=r.project_id
             WHERE t.delivery_id=? AND t.message_id IS NOT NULL"""


@dataclass(frozen=True, slots=True)
class SQLiteHistoryReader:
    db: sqlite3.Connection

    def origin(self, delivery_id: str) -> DeliveryOrigin | None:
        """共享分支不能证明来源，只按唯一投递号取已确认记录。"""
        try:
            row = self.db.execute(_ORIGIN, (delivery_id,)).fetchone()
        except sqlite3.Error as exc:
            raise StorageError("无法读取原投递") from exc
        return DeliveryOrigin(*row) if row else None

    def room(self, project_id: str, room_id: str) -> tuple[str, bool] | None:
        """同一快照读取标题和两级归档状态。"""
        try:
            row = self.db.execute(
                """SELECT r.name, r.archived OR p.archived FROM rooms r
                   JOIN projects p USING(project_id)
                   WHERE r.project_id=? AND r.room_id=?""",
                (project_id, room_id),
            ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError("无法读取 Room 状态") from exc
        return (row[0], bool(row[1])) if row else None

    def name(self, project_id: str, agent_id: str) -> str | None:
        """保留已退室、归档和已删除收件人的历史名称。"""
        try:
            row = self.db.execute(
                "SELECT name FROM project_agents WHERE project_id=? AND agent_id=?",
                (project_id, agent_id),
            ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError("无法读取历史收件人") from exc
        return row[0] if row else None


_ADDRESS = """room_id=? AND agent_id=? AND branch_id=?
    AND EXISTS (SELECT 1 FROM rooms r JOIN project_agents a USING(project_id)
                WHERE r.room_id=room_turns.room_id AND a.agent_id=room_turns.agent_id
                  AND r.project_id=?)"""


@dataclass(frozen=True, slots=True)
class _Receipt:
    db: sqlite3.Connection

    def record(self, request_id: str, origin: DeliveryOrigin) -> None:
        """投递回执只能指向本次预留，重放不重复写库。"""
        args = (request_id, origin.room_id, origin.agent_id, origin.branch_id, origin.project_id)
        where = f"client_request_id=? AND {_ADDRESS}"
        receipt = (origin.message_id, origin.delivery_id)
        if (
            self.db.execute(
                f"""UPDATE room_turns SET message_id=?,delivery_id=? WHERE {where}
                AND message_id IS NULL AND delivery_id IS NULL""",
                (*receipt, *args),
            ).rowcount
            == 1
        ):
            return
        if not self.db.execute(
            f"SELECT 1 FROM room_turns WHERE {where} AND message_id=? AND delivery_id=?",
            (*args, *receipt),
        ).fetchone():
            raise SubjectError("IDEMPOTENCY_CONFLICT", "回执与原投递记录不一致")

    def bind(self, origin: DeliveryOrigin, turn_id: str) -> bool:
        """只确认已有原投递，重复确认零变更。"""
        args = (
            origin.delivery_id,
            origin.message_id,
            origin.room_id,
            origin.agent_id,
            origin.branch_id,
            origin.project_id,
        )
        where = f"delivery_id=? AND message_id=? AND {_ADDRESS}"
        updated = self.db.execute(
            f"UPDATE room_turns SET turn_id=? WHERE {where} AND turn_id IS NULL", (turn_id, *args)
        )
        if updated.rowcount == 1:
            return True
        if self.db.execute(
            f"SELECT 1 FROM room_turns WHERE {where} AND turn_id=?", (*args, turn_id)
        ).fetchone():
            return False
        raise SubjectError("IDEMPOTENCY_CONFLICT", "轮次与原投递记录不一致")


@dataclass(frozen=True, slots=True)
class SQLiteConfirmationWriter:
    db: sqlite3.Connection

    @contextmanager
    def transaction(self) -> Iterator[_Receipt]:
        """登记投递和条件确认共同提交，错误时回滚整个回执。"""
        with transaction(self.db):
            yield _Receipt(self.db)
