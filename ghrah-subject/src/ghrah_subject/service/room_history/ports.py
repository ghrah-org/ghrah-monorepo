"""读取已确认的投递与历史展示信息。"""

from typing import Protocol

from ...entity.common import CallContext
from ...entity.room_history import DetailBlock, RoomChatReadInputDTO, Transcript
from ...entity.room_origin import DeliveryOrigin


class HistoryReader(Protocol):
    def origin(self, delivery_id: str) -> DeliveryOrigin | None:
        """按原投递号查证。"""
        ...

    def room(self, project_id: str, room_id: str) -> tuple[str, bool] | None:
        """返回原室标题和只读状态。"""
        ...

    def name(self, project_id: str, agent_id: str) -> str | None:
        """按项目核定收件人。"""
        ...


class TranscriptReader(Protocol):
    async def read(
        self, ctx: CallContext, request: RoomChatReadInputDTO
    ) -> Transcript | DetailBlock:
        """按原上下文向 Core 读取一页或一个版本块。"""
        ...
