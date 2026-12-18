"""消息与房间动作的薄门面。"""

from typing import Any

from entity import (
    ActionOutcome,
    CallContext,
)

from routing.actions import Action
from routing.codec import RawArguments
from routing.facades.base import as_outcome
from routing.routes import RouteSpec


class MessageFacade:
    """转调消息应用服务的读写动作。"""

    def __init__(self, messages: Any) -> None:
        """注入消息应用服务。"""
        self._messages = messages

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出消息动作路由。"""
        return (
            RouteSpec(Action.MESSAGE_SEND, RawArguments, self.message_send),
            RouteSpec(Action.MESSAGE_GET, RawArguments, self.message_get),
            RouteSpec(Action.MESSAGE_SEND_FROM, RawArguments, self.message_send_from),
            RouteSpec(Action.MESSAGE_GET_SENT, RawArguments, self.message_get_sent),
            RouteSpec(Action.MESSAGE_COMMIT_MANAGED, RawArguments, self.message_commit_managed),
        )

    async def message_send(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """发送一条消息。"""
        result = self._messages.send(context.principal, **dict(arguments.values))
        return as_outcome(result)

    async def message_get(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """读取一条消息。"""
        result = self._messages.get(context.principal, **dict(arguments.values))
        return as_outcome(result)

    async def message_send_from(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """以指定来源身份发送消息。"""
        result = self._messages.send_from(context.principal, **dict(arguments.values))
        return as_outcome(result)

    async def message_get_sent(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """读取已发送消息记录。"""
        result = self._messages.get_sent(context.principal, **dict(arguments.values))
        return as_outcome(result)

    async def message_commit_managed(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """提交受管消息效果。"""
        result = self._messages.commit(context.principal, **dict(arguments.values))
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
            RouteSpec(Action.ROOM_MESSAGE_APPEND, RawArguments, self.room_message_append),
            RouteSpec(Action.ROOM_TRANSCRIPT_READ, RawArguments, self.room_transcript_read),
            RouteSpec(Action.ROOM_BRANCH_CHECK, RawArguments, self.room_branch_check),
            RouteSpec(Action.ROOM_HISTORY_ARCHIVE, RawArguments, self.room_history_archive),
            RouteSpec(Action.ROOM_INPUT_RESPOND, RawArguments, self.room_input_respond),
            RouteSpec(Action.ROOM_MODEL_ATTACHMENT, RawArguments, self.room_model_attachment),
        )

    def _invoke(self, action: Action, arguments: RawArguments) -> ActionOutcome:
        return as_outcome(self._room_messages.invoke(action.value, dict(arguments.values)))

    async def room_message_append(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """向房间追加消息。"""
        return self._invoke(Action.ROOM_MESSAGE_APPEND, arguments)

    async def room_transcript_read(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """读取房间对话记录。"""
        return self._invoke(Action.ROOM_TRANSCRIPT_READ, arguments)

    async def room_branch_check(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """读取房间分支检查结果。"""
        return self._invoke(Action.ROOM_BRANCH_CHECK, arguments)

    async def room_history_archive(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """归档房间历史。"""
        return self._invoke(Action.ROOM_HISTORY_ARCHIVE, arguments)

    async def room_input_respond(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """提交房间人工输入响应。"""
        return self._invoke(Action.ROOM_INPUT_RESPOND, arguments)

    async def room_model_attachment(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """读取模型请求引用的房间附件。"""
        result = await self._assets.read(context.caller_domain_id, dict(arguments.values))
        return as_outcome(result)
