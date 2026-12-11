"""Project 直属 Room 的目录、标题和归档状态。"""

import sqlite3
from uuid import uuid4

from .projects import require_project
from .storage import SubjectError, Write, once, transaction
from .validation import PAGE_SIZE, page, page_args, request_key, resource_id, revision, text


def _room(row: sqlite3.Row) -> dict:
    return {**dict(row), "archived": bool(row["archived"])}


class Rooms:
    """按项目归属管理 Room 记录。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def _require(self, project_id: str, room_id: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM rooms WHERE project_id = ? AND room_id = ?",
            (resource_id(project_id), resource_id(room_id)),
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "项目下没有该 Room")
        return row

    def list(
        self,
        *,
        project_id: str,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
        include_archived: bool = False,
        include_member_summary: bool = False,
    ) -> dict:
        """按项目分页列出 Room。"""
        require_project(self._db, project_id)
        after, count = page_args(cursor, limit, include_archived)
        if type(include_member_summary) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "成员摘要选项无效")
        rows = self._db.execute(
            """
            SELECT * FROM rooms WHERE project_id = ? AND room_id > ? AND (? OR NOT archived)
            ORDER BY room_id LIMIT ?
        """,
            (project_id, after, include_archived, count),
        )
        items = [_room(row) for row in rows]
        if include_member_summary and items:
            self._add_member_summaries(project_id, items)
        return page(items, limit, "room_id")

    def _add_member_summaries(self, project_id: str, rooms: list[dict]) -> None:
        room_ids = [room["room_id"] for room in rooms]
        placeholders = ",".join("?" for _ in room_ids)
        summaries = {room_id: {"count": 0, "preview": []} for room_id in room_ids}
        rows = self._db.execute(
            f"""
            WITH members AS (
                SELECT m.room_id, m.agent_id, a.name,
                       COUNT(*) OVER (PARTITION BY m.room_id) AS member_count,
                       ROW_NUMBER() OVER (PARTITION BY m.room_id ORDER BY m.agent_id) AS position
                FROM room_members m JOIN project_agents a USING (agent_id)
                WHERE m.active AND a.project_id = ? AND m.room_id IN ({placeholders})
            )
            SELECT * FROM members WHERE position <= 4 ORDER BY room_id, position
            """,
            (project_id, *room_ids),
        )
        for row in rows:
            summary = summaries[row["room_id"]]
            summary["count"] = row["member_count"]
            summary["preview"].append({"agent_id": row["agent_id"], "name": row["name"]})
        for room in rooms:
            room["member_summary"] = summaries[room["room_id"]]

    def get(self, *, project_id: str, room_id: str, include_member_summary: bool = False) -> dict:
        """通过项目与 Room 的组合身份读取记录。"""
        if type(include_member_summary) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "成员摘要选项无效")
        room = _room(self._require(project_id, room_id))
        if include_member_summary:
            self._add_member_summaries(project_id, [room])
        return room

    def agent_session_room(
        self,
        project_id: str,
        agent_id: str,
        session_id: str,
        *,
        active: bool = False,
        include_delivery: bool = False,
    ) -> dict | None:
        """解析 Agent 会话的持久 Room 绑定，包括已移除成员保留的历史。"""
        row = self._db.execute(
            """SELECT r.room_id, r.name, r.archived, r.revision, m.active, m.default_branch_id
               FROM room_members m JOIN rooms r USING (room_id)
               WHERE r.project_id = ? AND m.agent_id = ? AND m.session_id = ?
                 AND (NOT ? OR m.active)""",
            (project_id, agent_id, session_id, active),
        ).fetchone()
        return self._member_room(row, include_delivery)

    def agent_room_delivery(self, project_id: str, agent_id: str, room_id: str) -> dict | None:
        """按 Room 成员关系读取投递状态和默认分支。"""
        row = self._db.execute(
            """SELECT r.room_id, r.name, r.archived, r.revision, m.active, m.default_branch_id
               FROM room_members m JOIN rooms r USING (room_id)
               WHERE r.project_id = ? AND m.agent_id = ? AND m.room_id = ?""",
            (project_id, agent_id, room_id),
        ).fetchone()
        return self._member_room(row, True)

    @staticmethod
    def _member_room(row: sqlite3.Row | None, include_delivery: bool) -> dict | None:
        if row is None:
            return None
        room = {"room_id": row["room_id"], "name": row["name"], "archived": bool(row["archived"])}
        if include_delivery:
            room.update(
                revision=row["revision"],
                active=bool(row["active"]),
                default_branch_id=row["default_branch_id"],
            )
        return room

    def create(self, principal: str, /, *, request_id: str, project_id: str, name: str) -> Write:
        """在有效项目下幂等创建 Room。"""
        name = text(name, 160)

        def insert() -> dict:
            require_project(self._db, project_id, writable=True)
            room_id = uuid4().hex
            self._db.execute(
                "INSERT INTO rooms (room_id, project_id, name) VALUES (?, ?, ?)",
                (room_id, project_id, name),
            )
            return self.get(project_id=project_id, room_id=room_id)

        return once(
            self._db,
            principal,
            "room_create",
            request_key(request_id),
            {"project_id": resource_id(project_id), "name": name},
            insert,
        )

    def update(self, *, project_id: str, room_id: str, expected_revision: int, name: str) -> Write:
        """按修订修改活动 Room 的标题。"""
        name = text(name, 160)
        with transaction(self._db):
            require_project(self._db, project_id, writable=True)
            old = self._require(project_id, room_id)
            revision(expected_revision, old["revision"])
            if old["archived"]:
                raise SubjectError("ROOM_ARCHIVED", "请先恢复已归档的 Room")
            if old["name"] == name:
                return Write(_room(old), False)
            self._db.execute(
                "UPDATE rooms SET name = ?, revision = revision + 1 WHERE room_id = ?",
                (name, room_id),
            )
            return Write(self.get(project_id=project_id, room_id=room_id), True)

    def archive(self, *, project_id: str, room_id: str, expected_revision: int) -> Write:
        """归档指定 Room。"""
        return self._set_archived(project_id, room_id, expected_revision, True)

    def restore(self, *, project_id: str, room_id: str, expected_revision: int) -> Write:
        """恢复指定 Room 并保留原 ID。"""
        return self._set_archived(project_id, room_id, expected_revision, False)

    def _set_archived(self, project_id: str, room_id: str, expected: int, archived: bool) -> Write:
        with transaction(self._db):
            require_project(self._db, project_id, writable=True)
            old = self._require(project_id, room_id)
            revision(expected, old["revision"])
            if bool(old["archived"]) == archived:
                return Write(_room(old), False)
            self._db.execute(
                "UPDATE rooms SET archived = ?, revision = revision + 1 WHERE room_id = ?",
                (archived, room_id),
            )
            return Write(self.get(project_id=project_id, room_id=room_id), True)
