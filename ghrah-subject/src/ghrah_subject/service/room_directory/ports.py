"""目录查询和写事务使用独立端口。"""

from contextlib import AbstractContextManager
from typing import Protocol

from ...entity.room_directory import (
    AgentRoomDelivery,
    RoomGetOutputDTO,
    RoomItem,
    RoomReceipt,
    RoomRecord,
)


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


class RoomTransaction(Protocol):
    """所有方法只在当前命令的同一写事务内使用。"""

    def receipt(self, principal: str, request_id: str) -> RoomReceipt | None:
        """读取该主体与请求号对应的首次创建回执。"""
        ...

    def project_archived(self, project_id: str) -> bool:
        """确认项目存在并返回当前归档状态。"""
        ...

    def current(self, project_id: str, room_id: str) -> RoomRecord | None:
        """读取项目下该室的当前修订和公开字段。"""
        ...

    def insert(self, room: RoomRecord) -> None:
        """插入初始目录项，未写入时抛错。"""
        ...

    def remember(self, principal: str, receipt: RoomReceipt) -> None:
        """保存首次创建回执，已存在时禁止覆盖。"""
        ...

    def change(self, previous: RoomRecord, updated: RoomRecord) -> bool:
        """按组合身份和原修订写入，返回是否命中一行。"""
        ...


class RoomDirectoryWriter(Protocol):
    """提交成功后才能将写入效果交付给调用方。"""

    def transaction(self) -> AbstractContextManager[RoomTransaction]:
        """在同一连接中提交或回滚本次命令的所有操作。"""
        ...
