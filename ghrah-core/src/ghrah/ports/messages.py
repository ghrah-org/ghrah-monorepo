"""Room 消息域运行时端口：隔离消息写入、轮次读取与人工输入确认。"""

from typing import Any, Protocol


class RoomRuntime(Protocol):
    """提供 Room 受理、归档、分支核对与人工输入响应所需的事实入口。"""

    def accept_external(
        self,
        sender: str,
        targets: tuple[Any, ...],
        submission: Any,
        *,
        room: Any,
        allow_new: bool,
    ) -> Any:
        """按已核定 Room 地址受理一条外部消息并返回批量回执。"""
        ...

    def read_branch(self, agent_id: str, branch_id: str) -> Any:
        """读取指定 Agent 的分支，不存在时抛出 CoreError。"""
        ...

    def require_writable(self, agent_id: str, branch_id: str) -> Any:
        """核对分支归属与写入状态后返回分支。"""
        ...

    def archive_through(self, room: Any) -> int:
        """返回指定 Room 已归档到的轮次序号。"""
        ...

    def turns(
        self,
        room: Any,
        *,
        before: int,
        after: int,
        limit: int,
    ) -> tuple[Any, ...]:
        """倒序读取指定 Room 的有界轮次页。"""
        ...

    def delivery(self, agent_id: str, delivery_id: str) -> Any:
        """按投递标识读取未消费或已归入轮次的消息。"""
        ...

    def turn(self, agent_id: str, turn_id: str) -> Any:
        """读取指定 Agent 下的单个轮次。"""
        ...

    def tool_statuses(self, room: Any, turn_ids: tuple[str, ...]) -> dict[str, list[Any]]:
        """读取指定轮次集合的工具进度。"""
        ...

    def pending_inputs(
        self,
        room: Any,
        turn_ids: tuple[str, ...],
        *,
        kind: str,
    ) -> dict[str, Any]:
        """读取指定轮次集合中待处理的一类人工输入请求。"""
        ...

    def archive_history(self, room: Any) -> bool:
        """归档 Room 中已完成的旧轮次并返回是否发生变化。"""
        ...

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
        """按调用方归一化规则提交人工输入答复并返回结果与变化标记。"""
        ...
