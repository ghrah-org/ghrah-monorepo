"""聊天命令只跨组件传递核定参数，不跨远程等待持有主库写锁。"""

import re
from dataclasses import dataclass

from ...entity.common import CallContext, StorageError, SubjectError
from ...entity.identifiers import resource_id
from ...entity.room_dispatch import (
    ApprovalAnswer,
    ChatError,
    RoomChatArchiveInputDTO,
    RoomChatArchiveOutputDTO,
    RoomChatSendInputDTO,
    RoomChatSendOutputDTO,
    RoomHumanInputRespondInputDTO,
    RoomHumanInputRespondOutputDTO,
)
from ..room_history.ports import HistoryReader
from ..room_members.queries import RoomMemberQueries
from .commands import RoomDispatchCommands
from .ports import RoomMessages


@dataclass(frozen=True, slots=True)
class RoomChatCommands:
    dispatch: RoomDispatchCommands
    rooms: HistoryReader
    members: RoomMemberQueries
    core: RoomMessages
    human_input_enabled: bool

    async def send(self, ctx: CallContext, request: RoomChatSendInputDTO) -> RoomChatSendOutputDTO:
        """先提交本地预留，再调用 Core，最后按原地址保存唯一投递。"""
        reservation = self.dispatch.prepare(request)
        address = reservation.address
        try:
            result = await self.core.send(ctx, request, reservation)
        except ChatError as exc:
            if exc.effect == "NO_EFFECT":
                try:
                    self.dispatch.discard(reservation)
                except StorageError as failure:
                    raise ChatError(
                        "STORAGE_UNAVAILABLE", "请求未生效，预留释放失败", exc.effect
                    ) from failure
            if exc.code == "TARGET_READ_ONLY":
                raise ChatError("ROOM_READ_ONLY", "该成员当前无法接收新消息", exc.effect) from exc
            raise
        receipt = result.value
        if len(receipt.deliveries) != 1:
            raise ChatError("CORE_UNAVAILABLE", "无法核对唯一投递，请用原请求重试")
        (delivery,) = receipt.deliveries
        if (
            receipt.client_request_id != address.client_request_id
            or not re.fullmatch(r"[0-9]{1,19}", delivery.sequence)
            or delivery.agent_id != address.agent_id
            or delivery.branch_id != address.branch_id
            or receipt.branch_head.branch_id != address.branch_id
            or delivery.purpose != request.purpose
            or delivery.target_turn_id != request.target_turn_id
            or (receipt.created and not reservation.allow_new)
        ):
            raise ChatError("CORE_UNAVAILABLE", "投递回执与原请求不符，请用原请求重试")
        try:
            self.dispatch.record(
                address, receipt.message_id, delivery.delivery_id, delivery.turn_id
            )
        except SubjectError as exc:
            raise ChatError("CORE_UNAVAILABLE", "无法核对原投递，请用原请求重试") from exc
        except StorageError as exc:
            raise ChatError(
                "STORAGE_UNAVAILABLE",
                "投递已受理，回执保存失败，请用原请求重试",
                "EFFECT_OCCURRED" if result.effect == "EFFECT_OCCURRED" else "UNKNOWN",
            ) from exc
        return result

    def _writable(self, project_id: str, room_id: str) -> None:
        info = self.rooms.room(resource_id(project_id), resource_id(room_id))
        if not info:
            raise SubjectError("NOT_FOUND", "项目下没有该 Room")
        if info[1]:
            raise SubjectError("ROOM_READ_ONLY", "此 Room 只读")

    async def archive(
        self, ctx: CallContext, request: RoomChatArchiveInputDTO
    ) -> RoomChatArchiveOutputDTO:
        """归档边界仅由 Core 决定，不改变 Room 的目录状态。"""
        self._writable(request.project_id, request.room_id)
        return await self.core.archive(ctx, request)

    async def respond(
        self, ctx: CallContext, request: RoomHumanInputRespondInputDTO
    ) -> RoomHumanInputRespondOutputDTO:
        """核对本地答复资格，原等待身份、到期状态与答案由 Core 结算。"""
        if not self.human_input_enabled:
            raise SubjectError("ACCESS_DENIED", "此发行版未开放人类输入答复")
        self._writable(request.project_id, request.room_id)
        _, active = self.members.chat_target(request.project_id, request.room_id, request.agent_id)
        if not active:
            raise SubjectError("ROOM_READ_ONLY", "原成员已停用")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", request.request_id):
            raise SubjectError("INVALID_ARGUMENT", "等待编号无效")
        requires_approval = request.kind != "ask"
        if requires_approval != isinstance(request.answers, ApprovalAnswer):
            raise SubjectError("INVALID_ARGUMENT", "等待种类与答复格式不匹配")
        result = await self.core.respond(ctx, request)
        if result.value.request_id != request.request_id:
            raise ChatError("CORE_UNAVAILABLE", "答复回执与原等待不一致")
        return result
