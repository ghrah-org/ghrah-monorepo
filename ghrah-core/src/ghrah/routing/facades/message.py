"""消息与房间动作的薄门面。"""

from collections.abc import Callable
from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
    management,
)
from ghrah.entity.messages import (
    MessageCommitManagedDTO,
    MessageGetDTO,
    MessageGetSentDTO,
    MessageSendDTO,
    MessageSendFromDTO,
    RoomBranchCheckDTO,
    RoomHistoryArchiveDTO,
    RoomInputRespondDTO,
    RoomMessageAppendDTO,
    RoomModelAttachmentDTO,
    RoomTranscriptReadDTO,
)
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class MessageFacade:
    """转调消息应用服务的读写动作。"""

    def __init__(self, messages: Any, ask: Any = None) -> None:
        """注入消息应用服务。"""
        self._messages = messages
        self._ask = ask

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出消息动作路由。"""
        return (
            RouteSpec(Action.READ_HUMAN_INPUT, management.ReadHumanInputDTO, self.read_human_input),
            RouteSpec(
                Action.RESPOND_HUMAN_INPUT,
                management.RespondHumanInputDTO,
                self.respond_human_input,
            ),
            RouteSpec(Action.MESSAGE_SEND, MessageSendDTO, self.message_send),
            RouteSpec(Action.MESSAGE_GET, MessageGetDTO, self.message_get),
            RouteSpec(Action.MESSAGE_SEND_FROM, MessageSendFromDTO, self.message_send_from),
            RouteSpec(Action.MESSAGE_GET_SENT, MessageGetSentDTO, self.message_get_sent),
            RouteSpec(
                Action.MESSAGE_COMMIT_MANAGED,
                MessageCommitManagedDTO,
                self.message_commit_managed,
            ),
        )

    async def message_send(self, context: CallContext, arguments: MessageSendDTO) -> ActionOutcome:
        """发送一条消息。"""
        result = self._messages.send(context.principal, **arguments.as_wire())
        return as_outcome(result, Action.MESSAGE_SEND)

    async def message_get(self, context: CallContext, arguments: MessageGetDTO) -> ActionOutcome:
        """读取一条消息。"""
        result = self._messages.get(context.principal, **arguments.as_wire())
        return as_outcome(result, Action.MESSAGE_GET)

    async def message_send_from(
        self, context: CallContext, arguments: MessageSendFromDTO
    ) -> ActionOutcome:
        """以指定来源身份发送消息。"""
        result = self._messages.send_from(context.principal, **arguments.as_wire())
        return as_outcome(result, Action.MESSAGE_SEND_FROM)

    async def message_get_sent(
        self, context: CallContext, arguments: MessageGetSentDTO
    ) -> ActionOutcome:
        """读取已发送消息记录。"""
        result = self._messages.get_sent(context.principal, **arguments.as_wire())
        return as_outcome(result, Action.MESSAGE_GET_SENT)

    async def message_commit_managed(
        self, context: CallContext, arguments: MessageCommitManagedDTO
    ) -> ActionOutcome:
        """提交受管消息效果。"""
        result = self._messages.commit(context.principal, **arguments.as_wire())
        return as_outcome(result, Action.MESSAGE_COMMIT_MANAGED)

    async def read_human_input(
        self, context: CallContext, arguments: management.ReadHumanInputDTO
    ) -> ActionOutcome:
        """读取待答问题。"""
        return as_outcome(
            self._ask.read(context.principal, **arguments.as_wire()), Action.READ_HUMAN_INPUT
        )

    async def respond_human_input(
        self, context: CallContext, arguments: management.RespondHumanInputDTO
    ) -> ActionOutcome:
        """提交人工回答。"""
        return as_outcome(
            self._ask.respond(context.principal, **arguments.as_wire()), Action.RESPOND_HUMAN_INPUT
        )


class RoomFacade:
    """转调房间消息与模型附件读取动作。"""

    def __init__(
        self, room_messages: Any, assets: Any, require_owner: Callable[[str], None]
    ) -> None:
        """注入房间消息服务与模型附件读取服务。"""
        self._require_owner = require_owner
        self._room_messages = room_messages
        self._assets = assets

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出房间动作路由。"""
        return (
            RouteSpec(Action.ROOM_MESSAGE_APPEND, RoomMessageAppendDTO, self.room_message_append),
            RouteSpec(
                Action.ROOM_TRANSCRIPT_READ, RoomTranscriptReadDTO, self.room_transcript_read
            ),
            RouteSpec(Action.ROOM_BRANCH_CHECK, RoomBranchCheckDTO, self.room_branch_check),
            RouteSpec(
                Action.ROOM_HISTORY_ARCHIVE, RoomHistoryArchiveDTO, self.room_history_archive
            ),
            RouteSpec(Action.ROOM_INPUT_RESPOND, RoomInputRespondDTO, self.room_input_respond),
            RouteSpec(
                Action.ROOM_MODEL_ATTACHMENT,
                RoomModelAttachmentDTO,
                self.room_model_attachment,
            ),
        )

    async def room_message_append(
        self, context: CallContext, arguments: RoomMessageAppendDTO
    ) -> ActionOutcome:
        """向房间追加消息。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._room_messages.append(**arguments.as_wire()), Action.ROOM_MESSAGE_APPEND
        )

    async def room_transcript_read(
        self, context: CallContext, arguments: RoomTranscriptReadDTO
    ) -> ActionOutcome:
        """读取房间对话记录。"""
        return as_outcome(
            self._room_messages.read(**arguments.as_wire()), Action.ROOM_TRANSCRIPT_READ
        )

    async def room_branch_check(
        self, context: CallContext, arguments: RoomBranchCheckDTO
    ) -> ActionOutcome:
        """读取房间分支检查结果。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._room_messages.check_branch(**arguments.as_wire()), Action.ROOM_BRANCH_CHECK
        )

    async def room_history_archive(
        self, context: CallContext, arguments: RoomHistoryArchiveDTO
    ) -> ActionOutcome:
        """归档房间历史。"""
        return as_outcome(
            self._room_messages.archive(**arguments.as_wire()), Action.ROOM_HISTORY_ARCHIVE
        )

    async def room_input_respond(
        self, context: CallContext, arguments: RoomInputRespondDTO
    ) -> ActionOutcome:
        """提交房间人工输入响应。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._room_messages.respond(**arguments.as_wire()), Action.ROOM_INPUT_RESPOND
        )

    async def room_model_attachment(
        self, context: CallContext, arguments: RoomModelAttachmentDTO
    ) -> ActionOutcome:
        """读取模型请求引用的房间附件。"""
        result = await self._assets.read(context.caller_domain_id, dict(arguments.as_wire()))
        return as_outcome(result, Action.ROOM_MODEL_ATTACHMENT)
