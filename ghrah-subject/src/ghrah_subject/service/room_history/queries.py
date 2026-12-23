"""从已确认投递和当前 Core 事实定位轮次，绝不推断共享分支的来源。"""

import re
from dataclasses import dataclass, replace

from ...entity.common import CallContext, SubjectError
from ...entity.identifiers import resource_id
from ...entity.room_history import (
    DeliveryDetail,
    DetailBlock,
    HistoryPage,
    HistoryTurn,
    RoomChatReadInputDTO,
    RoomChatReadOutputDTO,
    SummaryPage,
    TurnSummary,
)
from ...entity.room_origin import DeliveryOrigin
from .ports import HistoryReader, TranscriptReader


@dataclass(frozen=True, slots=True)
class TurnOrigins:
    reader: HistoryReader

    def lookup(
        self, project_id: str, agent_id: str, turn: dict, *, room_id: str | None = None
    ) -> str | None:
        """活动或挂起轮次只在原地址、投递与可用消息证据均一致时带出室号。"""
        if not turn.get("turn_id") or not turn.get("delivery_id"):
            return None
        origin = self.reader.origin(turn["delivery_id"])
        if not origin or not self.matches(origin, project_id, agent_id, turn, room_id):
            return None
        return origin.room_id

    @staticmethod
    def matches(
        origin: DeliveryOrigin, project_id: str, agent_id: str, turn: dict, room_id: str | None
    ) -> bool:
        """不以本地空轮次否定已核定的触发投递。"""
        return (
            origin.project_id == project_id == turn.get("project_id", project_id)
            and origin.agent_id == agent_id == turn.get("agent_id", agent_id)
            and origin.room_id == turn.get("room_id", origin.room_id)
            and (room_id is None or origin.room_id == room_id)
            and origin.branch_id == turn.get("branch_id")
            and origin.delivery_id == turn.get("delivery_id")
            and origin.message_id == turn.get("message_id", origin.message_id)
            and (origin.turn_id is None or origin.turn_id == turn.get("turn_id"))
        )

    def require_control(self, project_id: str, room_id: str, agent_id: str, target: dict) -> None:
        """本地先排除可判定冲突，触发投递、实例与代次仍由 Core 精确核定。"""
        for key in ("branch_id", "delivery_id", "turn_id"):
            resource_id(target.get(key))
        if self.lookup(project_id, agent_id, target, room_id=room_id) is None:
            raise SubjectError("TURN_NOT_FOUND", "该 Room 没有指定分支上的投递")


def _cursor(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch("[0-9]{1,19}", value) is not None


@dataclass(frozen=True, slots=True)
class RoomHistoryQueries:
    origins: TurnOrigins
    core: TranscriptReader
    attachments_enabled: bool
    human_input_enabled: bool

    def _name(self, project_id: str, agent_id: str) -> str:
        name = self.origins.reader.name(project_id, agent_id)
        if name is None:
            raise SubjectError("NOT_FOUND", "项目下没有该收件人")
        return name

    def _check(self, request: RoomChatReadInputDTO) -> None:
        if request.before is not None and not _cursor(request.before):
            raise SubjectError("INVALID_ARGUMENT", "历史游标无效")
        detail = request.detail
        if detail is None:
            return
        if (
            request.before is not None
            or request.summary
            or detail.offset < 0
            or (detail.offset and not detail.version)
        ):
            raise SubjectError("INVALID_ARGUMENT", "详情模式或偏移无效")
        resource_id(detail.agent_id)
        self._name(request.project_id, detail.agent_id)
        if isinstance(detail, DeliveryDetail):
            origin = self.origins.reader.origin(resource_id(detail.delivery_id))
            if origin and (origin.project_id, origin.room_id, origin.agent_id) != (
                request.project_id,
                request.room_id,
                detail.agent_id,
            ):
                raise SubjectError("NOT_FOUND", "室内没有该投递")
        else:
            resource_id(detail.turn_id)

    def _item(
        self, request: RoomChatReadInputDTO, turn: HistoryTurn | TurnSummary, names: dict[str, str]
    ) -> HistoryTurn | TurnSummary:
        if turn.room_id != request.room_id or not _cursor(turn.sequence):
            raise SubjectError("NOT_FOUND", "室内没有该轮次")
        # 旧历史或丢失回执的投递可由 Core 按室授权展示，不由此建立控制资格。
        origin = self.origins.reader.origin(turn.delivery_id)
        if origin and not self.origins.matches(
            origin,
            request.project_id,
            turn.agent_id,
            {
                "branch_id": turn.branch_id,
                "delivery_id": turn.delivery_id,
                "message_id": turn.message_id,
                "turn_id": turn.turn_id,
            },
            request.room_id,
        ):
            raise SubjectError("NOT_FOUND", "投递与原室不一致")
        if turn.agent_id not in names:
            names[turn.agent_id] = self._name(request.project_id, turn.agent_id)
        return replace(turn, agent_name=names[turn.agent_id])

    async def read(self, ctx: CallContext, request: RoomChatReadInputDTO) -> RoomChatReadOutputDTO:
        """校验单室范围，保留 Core 原页边界和版本块，不建立任何持久关联。"""
        project, room = resource_id(request.project_id), resource_id(request.room_id)
        info = self.origins.reader.room(project, room)
        if not info:
            raise SubjectError("NOT_FOUND", "项目下没有该 Room")
        self._check(request)
        result = await self.core.read(ctx, request)
        if isinstance(result, DetailBlock):
            if request.detail is None:
                raise SubjectError("CORE_UNAVAILABLE", "历史响应模式不符")
            return RoomChatReadOutputDTO(result)
        if (
            request.detail is not None
            or not _cursor(result.archive_through)
            or (result.next_before is not None and not _cursor(result.next_before))
        ):
            raise SubjectError("CORE_UNAVAILABLE", "历史游标无效")
        names = {}
        items = tuple(self._item(request, t, names) for t in result.turns)
        title, readonly = info
        values = (
            project,
            room,
            title,
            readonly,
            self.attachments_enabled,
            self.human_input_enabled,
            result.next_before,
            result.archive_through,
        )
        if request.summary:
            if not all(isinstance(t, TurnSummary) for t in items):
                raise SubjectError("CORE_UNAVAILABLE", "历史摘要无效")
            return RoomChatReadOutputDTO(SummaryPage(*values, items))
        return RoomChatReadOutputDTO(HistoryPage(*values, items))
