"""Project Room 的成员关系与 Core 会话引用。"""

import sqlite3
from collections.abc import Awaitable, Callable

from .agent_store import AgentStore
from .projects import require_project
from .rooms import Rooms
from .storage import SubjectError, Write, transaction
from .validation import PAGE_SIZE, page, page_args, resource_id, revision

ACTIONS = ("room_member_list", "room_member_add", "room_member_remove")


class RoomMembers:
    """保存归属和归档状态。会话由 Core 持有，移除成员后保留引用。"""

    def __init__(
        self,
        db: sqlite3.Connection,
        rooms: Rooms,
        agents: AgentStore,
        ensure_session: Callable[[str, str, str, str | None], Awaitable[tuple[str, str]]],
    ) -> None:
        self._db = db
        self._rooms = rooms
        self._agents = agents
        self._ensure_session = ensure_session

    def handlers(self) -> dict:
        """返回 Room 资源上的成员管理动作。"""
        return dict(zip(ACTIONS, (self.list, self.add, self.remove), strict=True))

    def list(
        self,
        *,
        project_id: str,
        room_id: str,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
        include_removed: bool = False,
    ) -> dict:
        """分页读取 Room 的成员，默认只含当前关系。"""
        self._rooms.get(project_id=project_id, room_id=room_id)
        after, count = page_args(cursor, limit, include_removed)
        rows = self._db.execute(
            """
            SELECT m.agent_id, m.session_id, m.default_branch_id, m.active, a.name, a.archived
            FROM room_members m JOIN project_agents a ON m.agent_id = a.agent_id
            WHERE m.room_id = ? AND a.project_id = ? AND m.agent_id > ? AND (? OR m.active)
              AND m.agent_id NOT IN (SELECT agent_id FROM agent_deletions)
            ORDER BY m.agent_id LIMIT ?
            """,
            (room_id, project_id, after, include_removed, count),
        )
        members = []
        for row in rows:
            member = {
                "agent_id": row["agent_id"],
                "session_id": row["session_id"],
                "name": row["name"],
                "active": bool(row["active"]),
                "archived": bool(row["archived"]),
            }
            if row["default_branch_id"] is not None:
                member["default_branch_id"] = row["default_branch_id"]
            members.append(member)
        return page(members, limit, "agent_id")

    def chat_target(
        self, project_id: str, room_id: str, agent_id: str
    ) -> tuple[str, str | None, bool]:
        """定位成员的持久会话和当前投递许可。"""
        agent = self._agents.get(project_id=project_id, agent_id=agent_id)
        member = self._member(room_id, agent_id)
        if member is None:
            raise SubjectError("ACCESS_DENIED", "该 Agent 不是此 Room 的成员")
        return (
            member["session_id"],
            member["default_branch_id"],
            bool(member["active"] and not agent["archived"] and not agent.get("deletion_state")),
        )

    def _writable_room(self, project_id: str, room_id: str, expected: int) -> dict:
        require_project(self._db, project_id, writable=True)
        room = self._rooms.get(project_id=project_id, room_id=room_id)
        revision(expected, room["revision"])
        if room["archived"]:
            raise SubjectError("ROOM_ARCHIVED", "请先恢复已归档的 Room")
        return room

    async def add(
        self, *, project_id: str, room_id: str, agent_id: str, expected_revision: int
    ) -> Write:
        """校验项目归属并保存 Room 的会话与默认投递分支。"""
        self._writable_room(project_id, room_id, expected_revision)
        self._agents.writable(project_id, agent_id)
        current = self._member(room_id, agent_id)
        session_id = current["session_id"] if current else None
        branch_id = current["default_branch_id"] if current else None
        if branch_id is None:
            session_id, branch_id = await self._ensure_session(
                project_id, room_id, agent_id, session_id
            )
        with transaction(self._db):
            room = self._writable_room(project_id, room_id, expected_revision)
            self._agents.writable(project_id, agent_id)
            current = self._member(room_id, agent_id)
            changed = current is None or not current["active"]
            needs_write = changed or current["default_branch_id"] is None
            if needs_write:
                self._db.execute(
                    """INSERT INTO room_members
                       (room_id, agent_id, session_id, default_branch_id, active)
                       VALUES (?, ?, ?, ?, 1)
                       ON CONFLICT (room_id, agent_id) DO UPDATE SET
                           active = 1,
                           default_branch_id = COALESCE(
                               room_members.default_branch_id, excluded.default_branch_id)""",
                    (room_id, agent_id, session_id, branch_id),
                )
            if current and current["default_branch_id"] is not None:
                branch_id = current["default_branch_id"]
            result = self._result(room, agent_id, session_id, branch_id, True, changed=changed)
            return Write(result.value, needs_write)

    async def backfill_default_branch(
        self, project_id: str, room_id: str, agent_id: str, session_id: str
    ) -> str:
        """将 Core 确认的旧会话主分支补入成员记录，保留已有默认选择。"""
        _, branch_id = await self._ensure_session(project_id, room_id, agent_id, session_id)
        with transaction(self._db):
            self._db.execute(
                """UPDATE room_members SET default_branch_id = ?
                   WHERE room_id = ? AND agent_id = ? AND session_id = ?
                         AND default_branch_id IS NULL""",
                (branch_id, room_id, agent_id, session_id),
            )
            current = self._member(room_id, agent_id)
            if current is None or current["session_id"] != session_id:
                raise SubjectError("NOT_FOUND", "Room 成员的会话引用已变更")
            return current["default_branch_id"]

    def remove(
        self, *, project_id: str, room_id: str, agent_id: str, expected_revision: int
    ) -> Write:
        """结束成员关系并保留已发生会话的引用。"""
        with transaction(self._db):
            room = self._writable_room(project_id, room_id, expected_revision)
            self._agents.get(project_id=project_id, agent_id=agent_id)
            current = self._member(room_id, agent_id)
            if not current:
                raise SubjectError("NOT_FOUND", "Room 内没有该成员")
            changed = bool(current["active"])
            if changed:
                self._db.execute(
                    "UPDATE room_members SET active = 0 WHERE room_id = ? AND agent_id = ?",
                    (room_id, agent_id),
                )
            return self._result(
                room,
                agent_id,
                current["session_id"],
                current["default_branch_id"],
                False,
                changed=changed,
            )

    def set_default_branch(
        self, project_id: str, room_id: str, agent_id: str, branch_id: str, expected_revision: int
    ) -> Write:
        """保存已由 Core 确认的分支地址，沿用 Room 成员修订。"""
        with transaction(self._db):
            room = self._writable_room(project_id, room_id, expected_revision)
            session_id, previous, active = self.chat_target(project_id, room_id, agent_id)
            if not active:
                raise SubjectError("ROOM_READ_ONLY", "该成员当前无法接收 Room 消息")
            changed = previous != branch_id
            if changed:
                self._db.execute(
                    "UPDATE room_members SET default_branch_id = ? "
                    "WHERE room_id = ? AND agent_id = ?",
                    (branch_id, room_id, agent_id),
                )
            return self._result(room, agent_id, session_id, branch_id, True, changed=changed)

    def _member(self, room_id: str, agent_id: str) -> sqlite3.Row | None:
        return self._db.execute(
            "SELECT session_id, default_branch_id, active FROM room_members "
            "WHERE room_id = ? AND agent_id = ?",
            (room_id, agent_id),
        ).fetchone()

    def _result(
        self,
        room: dict,
        agent_id: str,
        session_id: str,
        branch_id: str | None,
        active: bool,
        *,
        changed: bool,
    ) -> Write:
        room_id = resource_id(room["room_id"])
        if changed:
            self._db.execute(
                "UPDATE rooms SET revision = revision + 1 WHERE room_id = ?", (room_id,)
            )
        return Write(
            {
                "room_id": room_id,
                "agent_id": agent_id,
                "session_id": session_id,
                **({"default_branch_id": branch_id} if branch_id is not None else {}),
                "active": active,
                "revision": room["revision"] + int(changed),
            },
            changed,
        )
