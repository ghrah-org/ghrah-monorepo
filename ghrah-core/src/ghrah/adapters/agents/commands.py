"""把 Core 的分支、压缩与轮次控制原语适配为 Agent 命令端口。"""

from typing import Any, cast

from ghrah.legacy.agents.service.scheduler import AgentScheduler
from ghrah.legacy.communication.records import BranchTarget, TurnControlCommand
from ghrah.legacy.communication.turn_control import ControlAction
from ghrah.legacy.core import Core
from ghrah.ports.agents import ControlOperation


class AgentCommandAdapter:
    """连接 Core 写入能力与可选执行器，不承载校验或结果投影策略。"""

    def __init__(self, core: Core, execution: AgentScheduler | None) -> None:
        """持有 Core 写入入口及可选的轮次执行调度器。"""
        self._core = core
        self._execution = execution

    def require_branch(self, agent_id: str, branch_id: str) -> None:
        """读取分支以核对 Agent 归属，不存在时原样抛出 CoreError。"""
        self._core.action_chains.read_branch(agent_id, branch_id)

    def active_control_turn(self, agent_id: str, branch_id: str) -> Any | None:
        """读取指定分支上正在等待控制响应的轮次。"""
        return self._core.messages.branch_control_turn(BranchTarget(agent_id, branch_id))

    def turn(self, agent_id: str, turn_id: str) -> Any:
        """按 Agent 与轮次标识读取持久轮次。"""
        return self._core.messages.turn(agent_id, turn_id)

    def request_control(
        self,
        agent_id: str,
        *,
        branch_id: str,
        turn_id: str,
        delivery_id: str,
        generation: int,
        request_id: str,
        instance_id: str | None,
        operation: ControlOperation,
    ) -> tuple[Any, bool]:
        """构造精确控制命令，经调度器或 Core 控制通道提交。"""
        command = TurnControlCommand(
            branch_id, turn_id, delivery_id, generation, request_id, instance_id
        )
        action = cast(ControlAction, operation)
        if self._execution is None:
            return self._core.messages.controls.request(agent_id, command, action)
        return self._execution.control(agent_id, command, action)

    def create_branch(
        self,
        agent_id: str,
        *,
        name: str,
        request_id: str,
    ) -> tuple[dict[str, Any], bool]:
        """在 Agent 逻辑起点创建分支并透传原始结果与变化标记。"""
        return self._core.contexts.create_branch(agent_id, name, request_id)

    def fork(
        self,
        agent_id: str,
        *,
        branch_id: str,
        node_id: str,
        name: str,
        request_id: str,
        terminal_only: bool,
    ) -> tuple[Any, bool]:
        """派生子分支；仅终止态派生跳过已结算轮次检查。"""
        return self._core.contexts.fork(
            agent_id,
            branch_id,
            node_id,
            name,
            request_id,
            terminal_only=terminal_only,
            checked=not terminal_only,
        )

    def update_branch(
        self,
        agent_id: str,
        *,
        branch_id: str,
        name: str | None,
        expected_name: str | None,
        archive: bool,
    ) -> tuple[Any, bool]:
        """透传分支改名或归档命令的原始结果与变化标记。"""
        return self._core.contexts.update_branch(
            agent_id,
            branch_id,
            name=name,
            expected_name=expected_name,
            archive=archive,
        )

    def configure(
        self,
        agent_id: str,
        *,
        branch_id: str,
        expected_head: str,
        configuration: dict[str, Any],
        request_id: str,
        expected_revision: str | None = None,
        tool_selection: list[dict[str, Any]] | None,
        tool_policy_editable: bool,
    ) -> tuple[dict[str, Any], bool]:
        """在期望链头上提交执行配置并透传原始结果与变化标记。"""
        return self._core.contexts.configure(
            agent_id,
            branch_id,
            expected_head,
            configuration,
            request_id,
            expected_revision=expected_revision,
            tool_selection=tool_selection,
            tool_policy_editable=tool_policy_editable,
        )

    def submit_compaction(
        self,
        agent_id: str,
        *,
        branch_id: str,
        expected_head: str,
        request_id: str,
    ) -> tuple[dict[str, Any], bool]:
        """受理指定链头的分支压缩并透传原始结果与变化标记。"""
        return self._core.branch_compactions.submit(agent_id, branch_id, expected_head, request_id)

    def compaction_status(
        self,
        agent_id: str,
        *,
        branch_id: str,
        request_id: str | None,
    ) -> dict[str, Any]:
        """读取压缩请求及当前分支可见的摘要版本。"""
        return self._core.branch_compactions.status(agent_id, branch_id, request_id)

    def notify(self, agent_id: str) -> None:
        """有执行器时唤醒目标 Agent；无执行器时保持空操作。"""
        if self._execution is not None:
            self._execution.notify(agent_id)
