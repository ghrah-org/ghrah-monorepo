"""把既有 Core 的消息、分支与人工输入原语适配为 Room 运行时端口。"""

from typing import Any


class RoomRuntimeAdapter:
    """连接 Core 的 Room 消息权威与 ActionChain 状态。"""

    def __init__(self, core: Any) -> None:
        """持有提供消息、分支与人工输入事实的 Core。"""
        self._messages = core.messages
        self._chains = core.action_chains

    def accept_external(
        self,
        sender: str,
        targets: tuple[Any, ...],
        submission: Any,
        *,
        room: Any,
        allow_new: bool,
    ) -> Any:
        return self._messages.accept_external_many(
            sender,
            targets,
            submission,
            room=room,
            allow_new=allow_new,
        )

    def read_branch(self, agent_id: str, branch_id: str) -> Any:
        return self._chains.read_branch(agent_id, branch_id)

    def require_writable(self, agent_id: str, branch_id: str) -> Any:
        return self._chains.require_writable(agent_id, branch_id)

    def archive_through(self, room: Any) -> int:
        return self._messages.room_archive_through(room)

    def turns(
        self,
        room: Any,
        *,
        before: int,
        after: int,
        limit: int,
    ) -> tuple[Any, ...]:
        return self._messages.room_turns(
            room,
            before=before,
            after=after,
            limit=limit,
        )

    def delivery(self, agent_id: str, delivery_id: str) -> Any:
        """按投递标识读取未消费或已归入轮次的消息。"""
        return self._messages.delivery(agent_id, delivery_id)

    def turn(self, agent_id: str, turn_id: str) -> Any:
        return self._messages.turn(agent_id, turn_id)

    def tool_statuses(self, room: Any, turn_ids: tuple[str, ...]) -> dict[str, list[Any]]:
        return self._messages.room_tool_statuses(room, turn_ids)

    def pending_inputs(
        self,
        room: Any,
        turn_ids: tuple[str, ...],
        *,
        kind: str,
    ) -> dict[str, Any]:
        return self._messages.human_inputs.pending(room, turn_ids, kind=kind)

    def archive_history(self, room: Any) -> bool:
        return self._messages.archive_room_history(room)

    def respond(
        self,
        room: Any,
        agent_id: str,
        request_id: str,
        answers: Any,
        *,
        kind: str,
        normalize: Any,
    ) -> tuple[dict[str, Any], bool]:
        return self._messages.human_inputs.respond(
            room,
            agent_id,
            None,
            request_id,
            answers,
            kind=kind,
            normalize=normalize,
        )
