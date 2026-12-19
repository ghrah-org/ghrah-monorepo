"""单目标预留、回执与受信 Room 消息调用。"""

from contextlib import AbstractContextManager
from typing import Protocol

from ...entity.common import CallContext
from ...entity.room_attachments import Attachment
from ...entity.room_dispatch import (
    Address,
    Reservation,
    RoomChatArchiveInputDTO,
    RoomChatArchiveOutputDTO,
    RoomChatSendInputDTO,
    RoomChatSendOutputDTO,
    RoomHumanInputRespondInputDTO,
    RoomHumanInputRespondOutputDTO,
)
from ...entity.room_members import MemberKey, MemberState
from ...entity.room_origin import DeliveryOrigin


class DispatchTransaction(Protocol):
    def prior(self, key: str) -> tuple[Address, bool] | None:
        """按原号取出地址和是否已登记投递。"""
        ...

    def state(self, key: MemberKey) -> MemberState | None:
        """事务中核定室及成员的当前状态。"""
        ...

    def attachment(self, key: MemberKey, attachment_id: str) -> Attachment | None:
        """按原室读取已提交附件。"""
        ...

    def reserve(self, address: Address) -> None:
        """固定新请求的唯一地址。"""
        ...

    def discard(self, address: Address) -> None:
        """仅释放当前地址上仍未确认的预留。"""
        ...

    def record(self, address: Address, origin: DeliveryOrigin) -> None:
        """记录原预留地址的消息和投递号，重放仅核对。"""
        ...

    def bind(self, origin: DeliveryOrigin, turn_id: str) -> bool:
        """仅条件更新原投递的空轮次，已相同则不写。"""
        ...


class DispatchWriter(Protocol):
    def transaction(self) -> AbstractContextManager[DispatchTransaction]:
        """开启本地短事务。"""
        ...


class RoomMessages(Protocol):
    async def send(
        self, ctx: CallContext, request: RoomChatSendInputDTO, reservation: Reservation
    ) -> RoomChatSendOutputDTO:
        """使用原地址受理或核对单条投递。"""
        ...

    async def archive(
        self, ctx: CallContext, request: RoomChatArchiveInputDTO
    ) -> RoomChatArchiveOutputDTO:
        """仅由 Core 推进聊天归档线。"""
        ...

    async def respond(
        self, ctx: CallContext, request: RoomHumanInputRespondInputDTO
    ) -> RoomHumanInputRespondOutputDTO:
        """由 Core 核对原等待及答案。"""
        ...
