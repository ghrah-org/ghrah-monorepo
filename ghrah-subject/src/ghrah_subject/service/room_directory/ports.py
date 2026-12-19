"""目录读取端口，不提供修改或连接管理操作。"""

from typing import Protocol

from ...entity.room_directory import AgentRoomDelivery, RoomGetOutputDTO, RoomItem


class RoomDirectoryReader(Protocol):
    def scan(
        self, project_id: str, after: str, count: int, include_archived: bool, summary: bool
    ) -> tuple[RoomItem, ...] | None:
        """同一快照读取目录和可选摘要，项目不存在时返回 None。"""
        ...

    def room(self, project_id: str, room_id: str, summary: bool) -> RoomGetOutputDTO | None:
        """按项目和室的组合身份读取详情及可选摘要。"""
        ...

    def deliveries(
        self, project_id: str, agent_id: str, room_id: str | None
    ) -> tuple[AgentRoomDelivery, ...]:
        """列出当前关系，指定单室时也可定位原有关系。"""
        ...
