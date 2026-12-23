"""单目标投递使用原主库，不在两次短事务之间持锁。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ...entity.common import StorageError, SubjectError
from ...entity.room_attachments import Attachment
from ...entity.room_dispatch import Address
from ...entity.room_members import MemberKey, MemberState
from ...entity.room_origin import DeliveryOrigin
from ...storage import transaction
from .attachments import SQLiteAttachmentReader
from .room_reader import SQLiteRoomReader

_ADDRESS = """room_id=? AND agent_id=? AND branch_id=?
    AND EXISTS (SELECT 1 FROM rooms r JOIN project_agents a USING(project_id)
                WHERE r.room_id=room_turns.room_id AND a.agent_id=room_turns.agent_id
                  AND r.project_id=?)"""


@dataclass(frozen=True, slots=True)
class _DispatchTransaction:
    db: sqlite3.Connection

    def prior(self, key: str) -> tuple[Address, bool] | None:
        """按全局请求号读取原室、显式分支标志及投递状态。"""
        row = self.db.execute(
            """SELECT r.project_id,t.room_id,t.agent_id,t.branch_id,t.explicit,t.delivery_id
               FROM room_turns t JOIN rooms r ON r.room_id=t.room_id
               WHERE t.client_request_id=?""",
            (key,),
        ).fetchone()
        if row is None:
            return None
        project, room, agent, branch, explicit, delivery = row
        return Address(project, room, agent, key, branch, bool(explicit)), delivery is not None

    def state(self, key: MemberKey) -> MemberState | None:
        """在预留事务中复用成员资格查询。"""
        return SQLiteRoomReader(self.db).state(key)

    def attachment(self, key: MemberKey, attachment_id: str) -> Attachment | None:
        """只读取当前室已提交的成品元数据。"""
        return SQLiteAttachmentReader(self.db).describe(key.project_id, key.room_id, attachment_id)

    def reserve(self, address: Address) -> None:
        """仅固定原版主库已有的地址字段。"""
        result = self.db.execute(
            """INSERT INTO room_turns (client_request_id,room_id,agent_id,branch_id,explicit)
               VALUES (?,?,?,?,?)""",
            (
                address.client_request_id,
                address.room_id,
                address.agent_id,
                address.branch_id,
                address.explicit,
            ),
        )
        if result.rowcount != 1:
            raise StorageError("投递预留失败")

    def discard(self, address: Address) -> None:
        """原地址、显式标志及未确认状态必须同时匹配。"""
        self.db.execute(
            f"""DELETE FROM room_turns WHERE client_request_id=? AND explicit=?
            AND message_id IS NULL AND delivery_id IS NULL AND turn_id IS NULL AND {_ADDRESS}""",
            (
                address.client_request_id,
                address.explicit,
                address.room_id,
                address.agent_id,
                address.branch_id,
                address.project_id,
            ),
        )

    def record(self, address: Address, origin: DeliveryOrigin) -> None:
        """投递回执只能指向本次预留，重放不重复写库。"""
        args = (
            address.client_request_id,
            address.explicit,
            origin.room_id,
            origin.agent_id,
            origin.branch_id,
            origin.project_id,
        )
        where = f"client_request_id=? AND explicit=? AND {_ADDRESS}"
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
class SQLiteDispatchWriter:
    db: sqlite3.Connection

    @contextmanager
    def transaction(self) -> Iterator[_DispatchTransaction]:
        """登记投递和条件确认共同提交，错误时回滚整个回执。"""
        if self.db.in_transaction:
            raise StorageError("投递操作不能借用未完成的事务")
        try:
            with transaction(self.db):
                yield _DispatchTransaction(self.db)
        except sqlite3.Error as exc:
            raise StorageError("投递事务未完成") from exc
