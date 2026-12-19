"""室目录与投递关系的只读查询。"""

from dataclasses import asdict, dataclass

from ...entity.common import SubjectError
from ...entity.identifiers import resource_id
from ...entity.paging import page_args, page_length
from ...entity.room_directory import (
    AgentRoomDelivery,
    RoomGetInputDTO,
    RoomGetOutputDTO,
    RoomItem,
    RoomListInputDTO,
    RoomListOutputDTO,
)
from .ports import RoomDirectoryReader


def _summary(enabled: bool) -> bool:
    if type(enabled) is not bool:
        raise SubjectError("INVALID_ARGUMENT", "成员摘要选项无效")
    return enabled


def _public(item: RoomItem) -> dict:
    value = asdict(item)
    if item.member_summary is None:
        del value["member_summary"]
    return value


@dataclass(frozen=True, slots=True)
class RoomDirectoryQueries:
    reader: RoomDirectoryReader

    def list(self, request: RoomListInputDTO) -> RoomListOutputDTO:
        """按室标识续页，只对公开字段计算字节预算。"""
        after, count = page_args(request.cursor, request.limit, request.include_archived)
        items = self.reader.scan(
            resource_id(request.project_id),
            after,
            count,
            request.include_archived,
            _summary(request.include_member_summary),
        )
        if items is None:
            raise SubjectError("NOT_FOUND", "项目不存在")
        size = page_length((_public(item) for item in items), request.limit)
        cursor = items[size - 1].room_id if size < len(items) else None
        return RoomListOutputDTO(items[:size], cursor)

    def get(self, request: RoomGetInputDTO) -> RoomGetOutputDTO:
        """归档室仍可读取，跨项目与不存在的室使用相同错误。"""
        item = self.reader.room(
            resource_id(request.project_id),
            resource_id(request.room_id),
            _summary(request.include_member_summary),
        )
        if item is None:
            raise SubjectError("NOT_FOUND", "项目下没有该 Room")
        return item

    def deliveries(
        self, project_id: str, agent_id: str, room_id: str | None = None
    ) -> tuple[AgentRoomDelivery, ...]:
        """保留原投递定位语义，成员选择器的过滤不影响历史读取。"""
        return self.reader.deliveries(
            resource_id(project_id),
            resource_id(agent_id),
            resource_id(room_id) if room_id is not None else None,
        )

    def delivery(self, project_id: str, agent_id: str, room_id: str) -> AgentRoomDelivery | None:
        """指定室时保留历史关系，调用方按动作决定是否要求活动成员。"""
        rows = self.deliveries(project_id, agent_id, room_id)
        return rows[0] if rows else None
