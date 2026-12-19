"""Room 投递记录及过渡期的目录读取委托。"""

import sqlite3

from .bootstrap.room_queries import room_queries
from .bootstrap.rooms import dispatch_commands
from .entity.room_directory import RoomGetInputDTO, RoomListInputDTO
from .serialization import encode
from .service.room_directory.queries import RoomDirectoryQueries
from .storage import SubjectError, transaction
from .validation import PAGE_SIZE, request_key


class Rooms:
    """保留投递记录，原有内部读调用委托给只读服务。"""

    def __init__(
        self, db: sqlite3.Connection, directory: RoomDirectoryQueries | None = None
    ) -> None:
        self._db = db
        self.directory = directory or room_queries(db).directory
        self._dispatch = dispatch_commands(db)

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
        return encode(
            self.directory.list(
                RoomListInputDTO(
                    project_id, cursor, limit, include_archived, include_member_summary
                )
            )
        )

    def get(self, *, project_id: str, room_id: str, include_member_summary: bool = False) -> dict:
        """将类型化详情转换为旧内部调用需要的字段。"""
        return encode(
            self.directory.get(RoomGetInputDTO(project_id, room_id, include_member_summary))
        )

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

    def record_turn(
        self, request_id: str, message_id: str, delivery: dict, *, project_id: str, room_id: str
    ) -> None:
        """受信发送回执与轮次确认同事务，重放不能替换旧地址或投递。"""
        self._dispatch.record(project_id, room_id, request_id, message_id, delivery)
