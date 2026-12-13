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

    def prepare_turn(
        self,
        request_id: str,
        room_id: str,
        agent_id: str,
        branch_id: str,
        *,
        explicit: bool,
        allow_new: bool,
    ) -> tuple[str, bool]:
        """在投递前固定分支。即使回执丢失，重试也沿用第一次解析的地址。"""
        with transaction(self._db):
            row = self._db.execute(
                "SELECT * FROM room_turns WHERE client_request_id = ?", (request_key(request_id),)
            ).fetchone()
            if row is not None:
                if (
                    row["room_id"] != room_id
                    or row["agent_id"] != agent_id
                    or row["explicit"] != explicit
                    or (explicit and row["branch_id"] != branch_id)
                ):
                    raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于另一个投递目标")
                return row["branch_id"], False
            if not allow_new:
                raise SubjectError("ROOM_READ_ONLY", "该成员当前无法接收新消息")
            self._db.execute(
                """INSERT INTO room_turns
                   (client_request_id, room_id, agent_id, branch_id, explicit)
                   VALUES (?, ?, ?, ?, ?)""",
                (request_id, room_id, agent_id, branch_id, explicit),
            )
            return branch_id, True

    def discard_turn(self, request_id: str) -> None:
        """仅在首次投递明确未生效时释放本次预留的请求号。"""
        self._db.execute(
            "DELETE FROM room_turns WHERE client_request_id = ? AND message_id IS NULL",
            (request_id,),
        )

    def record_turn(self, request_id: str, message_id: str, delivery: dict) -> None:
        """仅当完整回执与预留地址匹配时记录，禁止重试替换旧回执。"""
        receipt = (
            resource_id(message_id),
            resource_id(delivery["turn_id"]) if delivery.get("turn_id") is not None else None,
            resource_id(delivery.get("delivery_id")),
        )
        with transaction(self._db):
            updated = self._db.execute(
                """UPDATE room_turns SET message_id = ?, turn_id = COALESCE(turn_id, ?),
                          delivery_id = ?
                   WHERE client_request_id = ? AND agent_id = ? AND branch_id = ?
                     AND (message_id IS NULL OR
                          (message_id = ? AND (turn_id IS NULL OR turn_id = COALESCE(?,turn_id))
                           AND delivery_id = ?))""",
                (
                    *receipt,
                    request_id,
                    resource_id(delivery.get("agent_id")),
                    resource_id(delivery.get("branch_id")),
                    *receipt,
                ),
            )
            if not updated.rowcount:
                raise SubjectError("IDEMPOTENCY_CONFLICT", "回执与原投递记录不一致")

    def require_control_delivery(
        self, room_id: str, agent_id: str, branch_id: str, delivery_id: str
    ) -> None:
        """用已确认的原投递限定控制范围，不从浏览器请求回填轮次标识。"""
        row = self._db.execute(
            """SELECT 1 FROM room_turns
               WHERE room_id=? AND agent_id=? AND branch_id=? AND delivery_id=?""",
            (room_id, agent_id, resource_id(branch_id), resource_id(delivery_id)),
        ).fetchone()
        if row is None:
            raise SubjectError("TURN_NOT_FOUND", "该 Room 没有指定分支上的投递")

    def turn_room(self, agent_id: str, turn: dict, *, room_id: str | None = None) -> str | None:
        """仅按原投递的地址关联实际轮次，同一分支可以被多个 Room 使用。"""
        if not turn.get("turn_id"):
            return None
        row = self._db.execute(
            """SELECT room_id, turn_id FROM room_turns
               WHERE agent_id=? AND branch_id=? AND delivery_id=?""",
            (agent_id, turn["branch_id"], turn["delivery_id"]),
        ).fetchone()
        if row is None or (room_id is not None and room_id != row["room_id"]):
            return None
        if row["turn_id"] is None:
            updated = self._db.execute(
                """UPDATE room_turns SET turn_id=? WHERE delivery_id=?
                   AND (turn_id IS NULL OR turn_id=?)""",
                (turn["turn_id"], turn["delivery_id"], turn["turn_id"]),
            )
            return row["room_id"] if updated.rowcount else None
        return row["room_id"] if row["turn_id"] == turn["turn_id"] else None

    def agent_room_delivery(self, project_id: str, agent_id: str, room_id: str) -> dict | None:
        """按 Room 成员关系读取投递状态和默认分支。"""
        row = self._db.execute(
            """SELECT r.room_id, r.name, r.archived, r.revision, m.active, m.default_branch_id
               FROM room_members m JOIN rooms r USING (room_id)
               WHERE r.project_id = ? AND m.agent_id = ? AND m.room_id = ?""",
            (project_id, agent_id, room_id),
        ).fetchone()
        return self._member_room(row, True)

    def agent_room_deliveries(self, project_id: str, agent_id: str) -> list[dict]:
        """返回当前 Agent 在各 Room 的成员关系及默认投递引用。"""
        rows = self._db.execute(
            """SELECT r.room_id, r.name, r.archived, r.revision, m.active, m.default_branch_id
               FROM room_members m JOIN rooms r USING (room_id)
               WHERE r.project_id = ? AND m.agent_id = ? AND m.active = 1
               ORDER BY r.name, r.room_id""",
            (project_id, agent_id),
        )
        return [self._member_room(row, True) for row in rows]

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
