"""受信回执是确认轮次的唯一写入依据，读取不调用本服务。"""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from ...entity.common import SubjectError
from ...entity.identifiers import resource_id
from ...entity.room_origin import DeliveryOrigin


class ReceiptTransaction(Protocol):
    def record(self, request_id: str, origin: DeliveryOrigin) -> None:
        """记录原预留地址的消息和投递号，重放仅核对。"""
        ...

    def bind(self, origin: DeliveryOrigin, turn_id: str) -> bool:
        """仅条件更新原投递的空轮次，已相同则不写。"""
        ...


class ConfirmationWriter(Protocol):
    def transaction(self) -> AbstractContextManager[ReceiptTransaction]:
        """共用一次主库提交。"""
        ...


@dataclass(frozen=True, slots=True)
class RoomDispatchCommands:
    writer: ConfirmationWriter

    def record(
        self, project_id: str, room_id: str, request_id: str, message_id: str, delivery: dict
    ) -> None:
        """只允许受信发送回执建立投递，随后按同一地址确认已产生的轮次。"""
        origin = DeliveryOrigin(
            resource_id(project_id),
            resource_id(room_id),
            resource_id(delivery.get("agent_id")),
            resource_id(delivery.get("branch_id")),
            resource_id(message_id),
            resource_id(delivery.get("delivery_id")),
            None,
        )
        if (
            delivery.get("room_id", room_id) != room_id
            or delivery.get("project_id", project_id) != project_id
            or delivery.get("message_id", message_id) != message_id
        ):
            raise SubjectError("IDEMPOTENCY_CONFLICT", "回执与原室不一致")
        turn_id = delivery.get("turn_id")
        if turn_id is not None:
            resource_id(turn_id)
        with self.writer.transaction() as tx:
            tx.record(request_id, origin)
            if turn_id is not None:
                tx.bind(origin, turn_id)

    def confirm(self, origin: DeliveryOrigin, turn_id: str) -> bool:
        """内部确认只接受已登记的完整投递，不能为预留补造回执。"""
        resource_id(turn_id)
        if origin.turn_id is not None and origin.turn_id != turn_id:
            raise SubjectError("IDEMPOTENCY_CONFLICT", "轮次与原投递记录不一致")
        with self.writer.transaction() as tx:
            return tx.bind(origin, turn_id)
