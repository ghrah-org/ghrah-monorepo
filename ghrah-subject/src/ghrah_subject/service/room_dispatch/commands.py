"""受信回执是确认轮次的唯一写入依据，读取不调用本服务。"""

import re
from dataclasses import dataclass

from ...entity.common import SubjectError
from ...entity.identifiers import request_key, resource_id
from ...entity.room_dispatch import Address, Reservation, RoomChatSendInputDTO
from ...entity.room_history import TextBlock
from ...entity.room_origin import DeliveryOrigin
from .ports import DispatchTransaction, DispatchWriter


def _content(tx: DispatchTransaction, request: RoomChatSendInputDTO) -> None:
    if (request.purpose == "targeted") != (request.target_turn_id is not None) or (
        request.target_turn_id is not None
        and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", request.target_turn_id)
    ):
        raise SubjectError("INVALID_ARGUMENT", "投递用途和指定轮次不匹配")
    if request.blocks is None:
        if not request.text.strip():
            raise SubjectError("INVALID_ARGUMENT", "请输入文本或内容块")
        return
    if request.text or not 1 <= len(request.blocks) <= 8:
        raise SubjectError("INVALID_ARGUMENT", "请提交文本或一至八个内容块")
    for block in request.blocks:
        if isinstance(block, TextBlock):
            if not block.text.strip():
                raise SubjectError("INVALID_ARGUMENT", "消息文本块为空")
            continue
        item = tx.attachment(request, resource_id(block.attachment_id))
        if item is None:
            raise SubjectError("NOT_FOUND", "Room 附件不存在")
        if block.type != ("image" if item.mime.startswith("image/") else "file"):
            raise SubjectError("INVALID_ARGUMENT", "附件类型不符")


@dataclass(frozen=True, slots=True)
class RoomDispatchCommands:
    writer: DispatchWriter

    def prepare(self, request: RoomChatSendInputDTO) -> Reservation:
        """先核对原请求，再在同一事务中复查资格、附件并固定地址。"""
        project = resource_id(request.project_id)
        room = resource_id(request.room_id)
        agent = resource_id(request.agent_id)
        key = request_key(request.client_request_id)
        explicit = request.branch_id is not None
        if explicit:
            resource_id(request.branch_id)
        with self.writer.transaction() as tx:
            prior = tx.prior(key)
            if prior:
                original, confirmed = prior
                if original != Address(
                    project, room, agent, key, request.branch_id or original.branch_id, explicit
                ):
                    raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于另一投递目标")
            state = tx.state(request)
            if state is None or state.agent_archived is None:
                raise SubjectError("NOT_FOUND", "该项目下没有此 Room 或 Agent")
            member = state.member
            if member is None:
                raise SubjectError("ACCESS_DENIED", "该 Agent 不是此 Room 的成员")
            active = member.active and not (
                state.agent_archived
                or state.retiring
                or state.room_archived
                or state.project_archived
            )
            if not prior and not active:
                raise SubjectError("ROOM_READ_ONLY", "该成员当前无法接收新消息")
            _content(tx, request)
            if prior:
                # 已确认投递只允许查证，未决重试也必须重新核对当前资格。
                return Reservation(original, False, active and not confirmed)
            branch = resource_id(request.branch_id or member.default_branch_id)
            address = Address(project, room, agent, key, branch, explicit)
            tx.reserve(address)
            return Reservation(address, True, True)

    def discard(self, reservation: Reservation) -> None:
        """只撤回本次新建且已明确未生效的预留。"""
        if reservation.fresh:
            with self.writer.transaction() as tx:
                tx.discard(reservation.address)

    def record(
        self, address: Address, message_id: str, delivery_id: str, turn_id: str | None
    ) -> None:
        """只允许受信发送回执建立投递，随后按同一地址确认已产生的轮次。"""
        origin = DeliveryOrigin(
            address.project_id,
            address.room_id,
            address.agent_id,
            address.branch_id,
            resource_id(message_id),
            resource_id(delivery_id),
            None,
        )
        if turn_id is not None:
            resource_id(turn_id)
        with self.writer.transaction() as tx:
            tx.record(address, origin)
            if turn_id is not None:
                tx.bind(origin, turn_id)

    def confirm(self, origin: DeliveryOrigin, turn_id: str) -> bool:
        """内部确认只接受已登记的完整投递，不能为预留补造回执。"""
        resource_id(turn_id)
        if origin.turn_id is not None and origin.turn_id != turn_id:
            raise SubjectError("IDEMPOTENCY_CONFLICT", "轮次与原投递记录不一致")
        with self.writer.transaction() as tx:
            return tx.bind(origin, turn_id)
