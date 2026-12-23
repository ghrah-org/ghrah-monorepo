"""在现有 Subject 连接上按项目读取 Room，不打开文件或初始化数据。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ...entity.common import StorageError
from ...entity.room_directory import (
    PREVIEW_SIZE,
    AgentRoomDelivery,
    MemberPreview,
    MemberSummary,
    RoomGetOutputDTO,
    RoomItem,
)
from ...entity.room_members import MemberKey, Membership, MemberState, RoomMember

_COLUMNS = "room_id, project_id, name, archived, revision"
# 列表与摘要都排除删除意图，归档只影响投递资格。退出关系仅由成员列表显式选入。
_VISIBLE = """
FROM room_members m
JOIN project_agents a ON a.agent_id=m.agent_id
WHERE a.project_id=? AND NOT EXISTS (
    SELECT 1 FROM agent_deletions d WHERE d.agent_id=m.agent_id
)
"""


@dataclass(frozen=True, slots=True)
class SQLiteRoomReader:
    """只读投影。目录和摘要共享快照，旧命令内的读取沿用外层事务。"""

    _db: sqlite3.Connection

    @contextmanager
    def _snapshot(self) -> Iterator[None]:
        try:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN")
            try:
                yield
            finally:
                self._db.rollback()
        except sqlite3.Error as exc:
            raise StorageError("Room 数据读取失败") from exc

    def _summaries(self, project_id: str, ids: tuple[str, ...]) -> dict[str, MemberSummary]:
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        rows = self._db.execute(
            f"""WITH ranked AS (
                 SELECT m.room_id, m.agent_id, a.name,
                        count(*) OVER (PARTITION BY m.room_id) AS total,
                        row_number() OVER (PARTITION BY m.room_id ORDER BY m.agent_id) AS pos
                 {_VISIBLE} AND m.active=1 AND m.room_id IN ({marks})
                )
                SELECT room_id, agent_id, name, total FROM ranked
                WHERE pos<=? ORDER BY room_id, pos""",
            (project_id, *ids, PREVIEW_SIZE),
        )
        previews = {key: [] for key in ids}
        totals = {}
        for key, agent, name, count in rows:
            totals[key] = count
            previews[key].append(MemberPreview(agent, name))
        return {key: MemberSummary(totals.get(key, 0), tuple(previews[key])) for key in ids}

    def scan(
        self, project_id: str, after: str, count: int, include_archived: bool, summary: bool
    ) -> tuple[RoomItem, ...] | None:
        """先读取有界目录，额外探测项不参与摘要计算。"""
        with self._snapshot():
            if not self._db.execute(
                "SELECT 1 FROM projects WHERE project_id=?", (project_id,)
            ).fetchone():
                return None
            rows = self._db.execute(
                f"""SELECT {_COLUMNS} FROM rooms
                    WHERE project_id=? AND room_id>? AND (? OR archived=0)
                    ORDER BY room_id LIMIT ?""",
                (project_id, after, include_archived, count),
            ).fetchall()
            summaries = (
                self._summaries(project_id, tuple(row[0] for row in rows[: count - 1]))
                if summary
                else {}
            )
            return tuple(
                RoomItem(key, project, name, bool(archived), revision, summaries.get(key))
                for key, project, name, archived, revision in rows
            )

    def room(self, project_id: str, room_id: str, summary: bool) -> RoomGetOutputDTO | None:
        """只投影单室公开字段。"""
        with self._snapshot():
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM rooms WHERE project_id=? AND room_id=?",
                (project_id, room_id),
            ).fetchone()
            if row is None:
                return None
            key, project, name, archived, revision = row
            members = self._summaries(project_id, (key,))[key] if summary else None
            return RoomGetOutputDTO(key, project, name, bool(archived), revision, members)

    def members(
        self, project_id: str, room_id: str, after: str, count: int, include_removed: bool
    ) -> tuple[RoomMember, ...] | None:
        """在同一快照核对 Room 归属和成员关系。"""
        with self._snapshot():
            if not self._db.execute(
                "SELECT 1 FROM rooms WHERE project_id=? AND room_id=?", (project_id, room_id)
            ).fetchone():
                return None
            rows = self._db.execute(
                f"""SELECT m.agent_id, m.default_branch_id, a.name, m.active, a.archived
                    {_VISIBLE} AND m.room_id=? AND m.agent_id>? AND (? OR m.active=1)
                    ORDER BY m.agent_id LIMIT ?""",
                (project_id, room_id, after, include_removed, count),
            )
            return tuple(
                RoomMember(agent, branch, name, bool(active), bool(archived))
                for agent, branch, name, active, archived in rows
            )

    def deliveries(
        self, project_id: str, agent_id: str, room_id: str | None
    ) -> tuple[AgentRoomDelivery, ...]:
        """按原 Agent 与室的关系查找投递引用，不借成员选择器裁剪历史。"""
        with self._snapshot():
            rows = self._db.execute(
                """SELECT r.room_id, r.name, r.archived, r.revision, m.active, m.default_branch_id
                   FROM room_members m JOIN rooms r USING (room_id)
                   WHERE r.project_id=? AND m.agent_id=?
                     AND ((? IS NULL AND m.active=1) OR r.room_id=?)
                   ORDER BY r.name, r.room_id""",
                (project_id, agent_id, room_id, room_id),
            )
            return tuple(
                AgentRoomDelivery(key, name, bool(archived), revision, bool(active), branch)
                for key, name, archived, revision, active, branch in rows
            )

    def state(self, key: MemberKey) -> MemberState | None:
        """单条语句读取成员资格，保留退出、归档及删除中的引用以便历史定位。"""
        try:
            row = self._db.execute(
                """SELECT p.archived, r.archived, r.revision, a.archived,
                          d.agent_id IS NOT NULL, m.default_branch_id, m.active
                   FROM rooms r JOIN projects p USING(project_id)
                   LEFT JOIN project_agents a ON a.project_id=r.project_id AND a.agent_id=?
                   LEFT JOIN agent_deletions d ON d.agent_id=a.agent_id
                   LEFT JOIN room_members m ON m.room_id=r.room_id AND m.agent_id=a.agent_id
                   WHERE r.project_id=? AND r.room_id=?""",
                (key.agent_id, key.project_id, key.room_id),
            ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError("成员资格读取失败") from exc
        if row is None:
            return None
        project, room, revision, agent, retiring, branch, active = row
        return MemberState(
            bool(project),
            bool(room),
            revision,
            None if agent is None else bool(agent),
            bool(retiring),
            Membership(branch, bool(active)) if branch is not None else None,
        )
