"""成员写入复用当前主库连接。删除清退只能参与外层事务。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ...entity.common import StorageError, SubjectError
from ...entity.room_members import MemberKey, MemberRevision, Membership, MemberState
from ...storage import transaction
from .room_reader import SQLiteRoomReader


@dataclass(frozen=True, slots=True)
class SQLiteMemberTransaction:
    db: sqlite3.Connection

    def state(self, key: MemberKey) -> MemberState | None:
        """在写锁内复查相同的资格字段。"""
        return SQLiteRoomReader(self.db).state(key)

    def change(
        self, request: MemberRevision, previous: Membership | None, member: Membership
    ) -> None:
        """仅覆盖已读到的原关系，修订条件落空时撤销关系变更。"""
        if not self.db.in_transaction:
            raise StorageError("成员变更需要主库事务")
        key = request.room_id, request.agent_id
        if previous is None:
            row = self.db.execute(
                """INSERT INTO room_members(room_id,agent_id,default_branch_id,active)
                   VALUES(?,?,?,?)""",
                (*key, member.default_branch_id, member.active),
            )
        elif previous.default_branch_id == member.default_branch_id:
            row = self.db.execute(
                """UPDATE room_members SET active=?
                   WHERE room_id=? AND agent_id=? AND default_branch_id=? AND active=?""",
                (member.active, *key, previous.default_branch_id, previous.active),
            )
        elif previous.active == member.active:
            row = self.db.execute(
                """UPDATE room_members SET default_branch_id=?
                   WHERE room_id=? AND agent_id=? AND default_branch_id=? AND active=?""",
                (member.default_branch_id, *key, previous.default_branch_id, previous.active),
            )
        else:
            row = self.db.execute(
                """UPDATE room_members SET default_branch_id=?, active=?
                   WHERE room_id=? AND agent_id=? AND default_branch_id=? AND active=?""",
                (
                    member.default_branch_id,
                    member.active,
                    *key,
                    previous.default_branch_id,
                    previous.active,
                ),
            )
        if row.rowcount != 1:
            raise StorageError("成员变更未生效")
        bumped = self.db.execute(
            """UPDATE rooms SET revision=revision+1
               WHERE project_id=? AND room_id=? AND revision=? AND archived=0""",
            (request.project_id, request.room_id, request.expected_revision),
        )
        if bumped.rowcount != 1:
            current = self.state(request)
            if current is None or current.revision != request.expected_revision:
                raise SubjectError("REVISION_CONFLICT", "Room 已变化，请刷新后重试")
            raise StorageError("Room 修订未生效")

    def pending(self, project_id: str, agent_id: str) -> bool:
        """只允许未完成删除的原身份在同一事务清退。"""
        if not self.db.in_transaction:
            raise StorageError("成员清退需要删除事务")
        return (
            self.db.execute(
                """SELECT 1 FROM project_agents a JOIN agent_deletions d USING(agent_id)
               WHERE a.project_id=? AND a.agent_id=? AND d.finished=0""",
                (project_id, agent_id),
            ).fetchone()
            is not None
        )

    def deactivate(self, project_id: str, agent_id: str) -> None:
        """锁内匹配活动关系数量。缺室、跨项目或任一漏写均撤销本次收尾。"""
        if not self.db.in_transaction:
            raise StorageError("成员清退需要删除事务")
        count = self.db.execute(
            "SELECT COUNT(*) FROM room_members WHERE agent_id=? AND active=1", (agent_id,)
        ).fetchone()[0]
        if not count:
            return
        bumped = self.db.execute(
            """UPDATE rooms SET revision=revision+1 WHERE project_id=? AND room_id IN (
                   SELECT room_id FROM room_members WHERE agent_id=? AND active=1)""",
            (project_id, agent_id),
        )
        if bumped.rowcount != count:
            raise StorageError("成员清退的 Room 修订数量不符")
        removed = self.db.execute(
            "UPDATE room_members SET active=0 WHERE agent_id=? AND active=1", (agent_id,)
        )
        if removed.rowcount != count:
            raise StorageError("成员清退未全部生效")


@dataclass(frozen=True, slots=True)
class SQLiteMemberWriter:
    db: sqlite3.Connection

    def state(self, key: MemberKey) -> MemberState | None:
        """核定分支前不允许调用方持有尚未结束的主库事务。"""
        if self.db.in_transaction:
            raise StorageError("不能在主库事务中核定远程分支")
        return SQLiteRoomReader(self.db).state(key)

    @contextmanager
    def transaction(self) -> Iterator[SQLiteMemberTransaction]:
        """在单一事务内复查并保存成员和室修订。"""
        try:
            with transaction(self.db):
                yield SQLiteMemberTransaction(self.db)
        except sqlite3.Error as exc:
            raise StorageError("Room 成员事务失败") from exc
