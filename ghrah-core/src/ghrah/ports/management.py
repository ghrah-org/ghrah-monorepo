"""普通 Agent 的持久管理与执行端口。"""

from typing import Any, Protocol

from ghrah.legacy.communication.records import BranchTarget, DeliveryView, RoomAddress


class ManagedAgentPort(Protocol):
    """只暴露身份、历史与运行操作，隔离模型客户端及存储。"""

    def creation_receipt(self, principal: str, request_id: str) -> dict:
        """读取指定主体的创建回执与退役状态。"""
        ...

    def require_owner(self, principal: str, agent_id: str) -> None:
        """核对持久身份的创建主体。"""
        ...

    def create(self, principal: str, /, **arguments: Any) -> tuple[dict, bool]:
        """原子提交身份、初始成员及创建回执。"""
        ...

    def execution_configure(self, **arguments: Any) -> tuple[dict, bool]:
        """更新执行槽位。"""
        ...

    def turn_completion(
        self, principal: str, domain_id: str, address: dict, summary: str | None
    ) -> bool:
        """由领域核对当前调用地址并提交完成回执。"""
        ...

    def history_events(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        ...

    def history_turn(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        ...

    def history_iteration(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        ...

    def history_state(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        ...

    def get(self, *, agent_id: str) -> tuple[dict, bool]:
        """读取运行状态和默认分支。"""
        ...

    def configure(
        self,
        *,
        agent_id: str,
        expected_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
        model_options: dict | None = None,
        max_iterations: int | None = None,
        communication_timeout: float | None = None,
    ) -> tuple[dict, bool]:
        """更新基础配置并隐藏内部模板。"""
        ...

    def branch_configuration(self, *, agent_id: str, branch_id: str) -> tuple[dict, bool]:
        """读取分支配置。"""
        ...

    def branch_configure(
        self,
        *,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
        expected_revision: str | None = None,
    ) -> tuple[dict, bool]:
        """按普通管理权限更新分支配置。"""
        ...

    def start(
        self, *, agent_id: str, instance_id: str, expected_revision: int
    ) -> tuple[dict, bool]:
        """用当前模型和人工输入通道启动实例。"""
        ...

    async def stop(self, *, agent_id: str, instance_id: str) -> tuple[dict, bool]:
        """按运行实例标识停止调度。"""
        ...

    def retire(self, *, agent_id: str, finish: bool) -> tuple[dict, bool]:
        """提交退役状态。"""
        ...


class ProjectAgentQueryPort(Protocol):
    """项目管理所需的只读查询。"""

    def model(self, agent_id: str) -> dict:
        """读取接纳版本和模型入口。"""
        ...

    def usage(self, agent_id: str, window: str, room_id: str | None) -> dict:
        """按窗口读取用量。"""
        ...

    def directory(
        self, agent_id: str, *, after: str | None, limit: int, branch_id: str | None, order: str
    ) -> tuple[tuple[Any, dict], ...]:
        """查询分支及活动时间。"""
        ...

    def branch_turns(
        self, target: BranchTarget, room: RoomAddress | None, *, before: int | None, limit: int
    ) -> tuple[DeliveryView, ...]:
        """按分支与房间读取轮次。"""
        ...
