"""Room 历史和已确认投递的只读投影。"""

import sqlite3
from dataclasses import dataclass

from ...entity.common import StorageError
from ...entity.room_origin import DeliveryOrigin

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
