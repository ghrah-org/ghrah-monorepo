"""消息与房间动作的薄门面。"""

from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.entity.common import InputDTO
from ghrah.entity.messages import (
    MessageCommitManagedInputDTO,
    MessageGetInputDTO,
    MessageGetSentInputDTO,
    MessageSendFromInputDTO,
    MessageSendInputDTO,
    RoomBranchCheckInputDTO,
    RoomHistoryArchiveInputDTO,
    RoomInputRespondInputDTO,
    RoomMessageAppendInputDTO,
    RoomModelAttachmentInputDTO,
    RoomTranscriptReadInputDTO,
)
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class MessageFacade:
    """转调消息应用服务的读写动作。"""

    def __init__(self, messages: Any) -> None:
        """注入消息应用服务。"""
        self._messages = messages

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出消息动作路由。"""
        return (
            RouteSpec(Action.MESSAGE_SEND, MessageSendInputDTO, self.message_send),
            RouteSpec(Action.MESSAGE_GET, MessageGetInputDTO, self.message_get),
            RouteSpec(Action.MESSAGE_SEND_FROM, MessageSendFromInputDTO, self.message_send_from),
            RouteSpec(Action.MESSAGE_GET_SENT, MessageGetSentInputDTO, self.message_get_sent),
            RouteSpec(
                Action.MESSAGE_COMMIT_MANAGED,
                MessageCommitManagedInputDTO,
                self.message_commit_managed,
            ),
        )

    async def message_send(
        self, context: CallContext, arguments: MessageSendInputDTO
    ) -> ActionOutcome:
        """发送一条消息。"""
        result = self._messages.send(context.principal, **arguments.as_wire())
        return as_outcome(result)

    async def message_get(
        self, context: CallContext, arguments: MessageGetInputDTO
    ) -> ActionOutcome:
        """读取一条消息。"""
        result = self._messages.get(context.principal, **arguments.as_wire())
        return as_outcome(result)

    async def message_send_from(
        self, context: CallContext, arguments: MessageSendFromInputDTO
    ) -> ActionOutcome:
        """以指定来源身份发送消息。"""
        result = self._messages.send_from(context.principal, **arguments.as_wire())
        return as_outcome(result)

    async def message_get_sent(
        self, context: CallContext, arguments: MessageGetSentInputDTO
    ) -> ActionOutcome:
        """读取已发送消息记录。"""
        result = self._messages.get_sent(context.principal, **arguments.as_wire())
        return as_outcome(result)

    async def message_commit_managed(
        self, context: CallContext, arguments: MessageCommitManagedInputDTO
    ) -> ActionOutcome:
        """提交受管消息效果。"""
        result = self._messages.commit(context.principal, **arguments.as_wire())
        return as_outcome(result)


class RoomFacade:
    """转调房间消息与模型附件读取动作。"""

    def __init__(self, room_messages: Any, assets: Any) -> None:
        """注入房间消息服务与模型附件读取服务。"""
        self._room_messages = room_messages
        self._assets = assets

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出房间动作路由。"""
        return (
            RouteSpec(
                Action.ROOM_MESSAGE_APPEND, RoomMessageAppendInputDTO, self.room_message_append
            ),
            RouteSpec(
                Action.ROOM_TRANSCRIPT_READ, RoomTranscriptReadInputDTO, self.room_transcript_read
            ),
            RouteSpec(Action.ROOM_BRANCH_CHECK, RoomBranchCheckInputDTO, self.room_branch_check),
            RouteSpec(
                Action.ROOM_HISTORY_ARCHIVE, RoomHistoryArchiveInputDTO, self.room_history_archive
            ),
            RouteSpec(Action.ROOM_INPUT_RESPOND, RoomInputRespondInputDTO, self.room_input_respond),
            RouteSpec(
                Action.ROOM_MODEL_ATTACHMENT,
                RoomModelAttachmentInputDTO,
                self.room_model_attachment,
            ),
        )

    def _invoke(self, action: Action, arguments: InputDTO) -> ActionOutcome:
        return as_outcome(self._room_messages.invoke(action.value, dict(arguments.as_wire())))

    async def room_message_append(
        self, context: CallContext, arguments: RoomMessageAppendInputDTO
    ) -> ActionOutcome:
        """向房间追加消息。"""
        return self._invoke(Action.ROOM_MESSAGE_APPEND, arguments)

    async def room_transcript_read(
        self, context: CallContext, arguments: RoomTranscriptReadInputDTO
    ) -> ActionOutcome:
        """读取房间对话记录。"""
        return self._invoke(Action.ROOM_TRANSCRIPT_READ, arguments)

    async def room_branch_check(
        self, context: CallContext, arguments: RoomBranchCheckInputDTO
    ) -> ActionOutcome:
        """读取房间分支检查结果。"""
        return self._invoke(Action.ROOM_BRANCH_CHECK, arguments)

    async def room_history_archive(
        self, context: CallContext, arguments: RoomHistoryArchiveInputDTO
    ) -> ActionOutcome:
        """归档房间历史。"""
        return self._invoke(Action.ROOM_HISTORY_ARCHIVE, arguments)

    async def room_input_respond(
        self, context: CallContext, arguments: RoomInputRespondInputDTO
    ) -> ActionOutcome:
        """提交房间人工输入响应。"""
        return self._invoke(Action.ROOM_INPUT_RESPOND, arguments)

    async def room_model_attachment(
        self, context: CallContext, arguments: RoomModelAttachmentInputDTO
    ) -> ActionOutcome:
        """读取模型请求引用的房间附件。"""
        result = await self._assets.read(context.caller_domain_id, dict(arguments.as_wire()))
        return as_outcome(result)
