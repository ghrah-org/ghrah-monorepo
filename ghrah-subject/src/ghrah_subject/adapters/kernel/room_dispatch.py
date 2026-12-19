"""复用受信消息端口并原样传递交付证据，不在适配器内决定重试。"""

from dataclasses import dataclass

from ghrah_core.message_management import MOUNT
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault

from ...entity.common import CallContext
from ...entity.room_dispatch import (
    AnswerReceipt,
    ArchiveReceipt,
    ChatError,
    Effect,
    Reservation,
    RoomChatArchiveInputDTO,
    RoomChatArchiveOutputDTO,
    RoomChatSendInputDTO,
    RoomChatSendOutputDTO,
    RoomHumanInputRespondInputDTO,
    RoomHumanInputRespondOutputDTO,
    SendReceipt,
)
from ...message_port import call_message_port
from ...serialization import encode, project_fields


@dataclass(frozen=True, slots=True)
class KernelRoomMessages:
    caller: KernelClient

    async def _call[T](
        self, ctx: CallContext, action: str, args: dict, model: type[T]
    ) -> tuple[T, Effect]:
        try:
            result = await call_message_port(self.caller, ctx, MOUNT, action, args)
        except ProviderFault as exc:
            raise ChatError(exc.code, str(exc), exc.effect) from exc
        try:
            if not isinstance(result.value, dict):
                raise ValueError("回执必须是对象")
            for key in ("project_id", "room_id", "agent_id"):
                if key in args and result.value.get(key, args[key]) != args[key]:
                    raise ValueError("回执归属不符")
            if model is SendReceipt:
                deliveries = result.value.get("deliveries")
                if (
                    not isinstance(deliveries, list)
                    or len(deliveries) != 1
                    or not isinstance(deliveries[0], dict)
                ):
                    raise ValueError("回执不是单条投递")
                for key in ("project_id", "room_id", "message_id"):
                    expected = result.value.get(key) if key == "message_id" else args[key]
                    if deliveries[0].get(key, expected) != expected:
                        raise ValueError("回执地址不符")
            return project_fields(model, result.value), result.reported_effect
        except (ValueError, TypeError, RecursionError) as exc:
            raise ChatError("CORE_UNAVAILABLE", "无法核对 Core 回执，请用原请求重试") from exc

    async def send(
        self, ctx: CallContext, request: RoomChatSendInputDTO, reservation: Reservation
    ) -> RoomChatSendOutputDTO:
        """使用原投递分支，调用方不能传入受理开关。"""
        args = encode(request)
        args.update(branch_id=reservation.address.branch_id, allow_new=reservation.allow_new)
        if request.blocks is None:
            del args["blocks"]
        return RoomChatSendOutputDTO(
            *await self._call(ctx, "room_message_append", args, SendReceipt)
        )

    async def archive(
        self, ctx: CallContext, request: RoomChatArchiveInputDTO
    ) -> RoomChatArchiveOutputDTO:
        """按原室推进聊天历史归档位置。"""
        return RoomChatArchiveOutputDTO(
            *await self._call(ctx, "room_history_archive", encode(request), ArchiveReceipt)
        )

    async def respond(
        self, ctx: CallContext, request: RoomHumanInputRespondInputDTO
    ) -> RoomHumanInputRespondOutputDTO:
        """按原室、等待号与种类答复。"""
        return RoomHumanInputRespondOutputDTO(
            *await self._call(ctx, "room_input_respond", encode(request), AnswerReceipt)
        )
