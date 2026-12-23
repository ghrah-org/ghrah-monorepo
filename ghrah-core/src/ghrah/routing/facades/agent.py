"""Agent 管理与生命周期控制的薄门面。"""

from collections.abc import Callable
from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
    management,
)
from ghrah.entity.agent import (
    AdmitDTO,
    AgentBranchConfigurationDTO,
    AgentBranchConfigureDTO,
    AgentBranchCreateDTO,
    AgentCaller,
    AgentConfigureDTO,
    AgentCreateDTO,
    AgentCreationGetDTO,
    AgentExecutionConfigureDTO,
    AgentGetDTO,
    AgentRetireDTO,
    AgentStartDTO,
    AgentStopDTO,
    WithdrawDTO,
)
from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class AgentFacade:
    """传递核定身份和已解码的管理请求。"""

    def __init__(
        self,
        *,
        caller: Callable[[CallContext], AgentCaller],
        administrator: str,
        managed_agents: Any,
        admissions: Any,
    ) -> None:
        """注入调用身份解析器、管理和接纳服务。"""
        self._caller = caller
        self._administrator = administrator
        self._managed_agents = managed_agents
        self._admissions = admissions

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出 Agent 管理与控制动作路由。"""
        return (
            RouteSpec(
                Action.AGENT_HISTORY_EVENTS,
                management.AgentHistoryEventsDTO,
                self.agent_history_events,
            ),
            RouteSpec(
                Action.AGENT_HISTORY_ITERATION,
                management.AgentHistoryIterationDTO,
                self.agent_history_iteration,
            ),
            RouteSpec(
                Action.AGENT_HISTORY_STATE,
                management.AgentHistoryStateDTO,
                self.agent_history_state,
            ),
            RouteSpec(
                Action.AGENT_HISTORY_TURN, management.AgentHistoryTurnDTO, self.agent_history_turn
            ),
            RouteSpec(Action.AGENT_TURN_ABORT, management.AgentTurnAbortDTO, self.agent_turn_abort),
            RouteSpec(
                Action.AGENT_TURN_COMPLETION,
                management.AgentTurnCompletionDTO,
                self.agent_turn_completion,
            ),
            RouteSpec(Action.AGENT_TURN_PAUSE, management.AgentTurnPauseDTO, self.agent_turn_pause),
            RouteSpec(
                Action.AGENT_TURN_RESUME, management.AgentTurnResumeDTO, self.agent_turn_resume
            ),
            RouteSpec(Action.AGENT_CREATE, AgentCreateDTO, self.agent_create),
            RouteSpec(Action.AGENT_CREATION_GET, AgentCreationGetDTO, self.agent_creation_get),
            RouteSpec(Action.AGENT_GET, AgentGetDTO, self.agent_get),
            RouteSpec(Action.AGENT_CONFIGURE, AgentConfigureDTO, self.agent_configure),
            RouteSpec(
                Action.AGENT_EXECUTION_CONFIGURE,
                AgentExecutionConfigureDTO,
                self.agent_execution_configure,
            ),
            RouteSpec(Action.AGENT_BRANCH_CREATE, AgentBranchCreateDTO, self.agent_branch_create),
            RouteSpec(
                Action.AGENT_BRANCH_CONFIGURATION,
                AgentBranchConfigurationDTO,
                self.agent_branch_configuration,
            ),
            RouteSpec(
                Action.AGENT_BRANCH_CONFIGURE,
                AgentBranchConfigureDTO,
                self.agent_branch_configure,
            ),
            RouteSpec(Action.AGENT_START, AgentStartDTO, self.agent_start),
            RouteSpec(Action.AGENT_STOP, AgentStopDTO, self.agent_stop),
            RouteSpec(Action.AGENT_RETIRE, AgentRetireDTO, self.agent_retire),
            RouteSpec(Action.ADMIT, AdmitDTO, self.admit),
            RouteSpec(Action.WITHDRAW, WithdrawDTO, self.withdraw),
        )

    def _require_admin(self, context: CallContext) -> None:
        if context.principal != self._administrator:
            raise CoreError("ACCESS_DENIED", "需要系统管理权限")

    async def agent_create(self, context: CallContext, arguments: AgentCreateDTO) -> ActionOutcome:
        """创建一个受管 Agent。"""
        return as_outcome(
            self._managed_agents.create(self._caller(context), arguments), Action.AGENT_CREATE
        )

    async def agent_creation_get(
        self, context: CallContext, arguments: AgentCreationGetDTO
    ) -> ActionOutcome:
        """在调用主体的命名空间查询创建回执。"""
        return as_outcome(
            self._managed_agents.creation_get(self._caller(context), arguments),
            Action.AGENT_CREATION_GET,
        )

    async def agent_get(self, context: CallContext, arguments: AgentGetDTO) -> ActionOutcome:
        """读取一个受管 Agent。"""
        return as_outcome(
            self._managed_agents.get(self._caller(context), arguments), Action.AGENT_GET
        )

    async def agent_configure(
        self, context: CallContext, arguments: AgentConfigureDTO
    ) -> ActionOutcome:
        """修改 Agent 基础配置。"""
        return as_outcome(
            self._managed_agents.configure(self._caller(context), arguments), Action.AGENT_CONFIGURE
        )

    async def agent_execution_configure(
        self, context: CallContext, arguments: AgentExecutionConfigureDTO
    ) -> ActionOutcome:
        """修改 Agent 执行配置。"""
        return as_outcome(
            self._managed_agents.execution_configure(self._caller(context), arguments),
            Action.AGENT_EXECUTION_CONFIGURE,
        )

    async def agent_branch_create(
        self, context: CallContext, arguments: AgentBranchCreateDTO
    ) -> ActionOutcome:
        """为 Agent 创建分支。"""
        return as_outcome(
            self._managed_agents.branch_create(self._caller(context), arguments),
            Action.AGENT_BRANCH_CREATE,
        )

    async def agent_branch_configuration(
        self, context: CallContext, arguments: AgentBranchConfigurationDTO
    ) -> ActionOutcome:
        """读取 Agent 分支配置。"""
        return as_outcome(
            self._managed_agents.branch_configuration(self._caller(context), arguments),
            Action.AGENT_BRANCH_CONFIGURATION,
        )

    async def agent_branch_configure(
        self, context: CallContext, arguments: AgentBranchConfigureDTO
    ) -> ActionOutcome:
        """修改 Agent 分支配置。"""
        return as_outcome(
            self._managed_agents.branch_configure(self._caller(context), arguments),
            Action.AGENT_BRANCH_CONFIGURE,
        )

    async def agent_start(self, context: CallContext, arguments: AgentStartDTO) -> ActionOutcome:
        """启动一个受管 Agent。"""
        return as_outcome(
            self._managed_agents.start(self._caller(context), arguments), Action.AGENT_START
        )

    async def agent_stop(self, context: CallContext, arguments: AgentStopDTO) -> ActionOutcome:
        """停止一个受管 Agent。"""
        return as_outcome(
            await self._managed_agents.stop(self._caller(context), arguments), Action.AGENT_STOP
        )

    async def agent_retire(self, context: CallContext, arguments: AgentRetireDTO) -> ActionOutcome:
        """退役一个受管 Agent。"""
        return as_outcome(
            self._managed_agents.retire(self._caller(context), arguments), Action.AGENT_RETIRE
        )

    async def admit(self, context: CallContext, arguments: AdmitDTO) -> ActionOutcome:
        """由系统管理员接纳一个 Agent 实例。"""
        self._require_admin(context)
        return as_outcome(await self._admissions.admit(dict(arguments.as_wire())), Action.ADMIT)

    async def withdraw(self, context: CallContext, arguments: WithdrawDTO) -> ActionOutcome:
        """由系统管理员撤回一个 Agent 实例。"""
        self._require_admin(context)
        return as_outcome(
            await self._admissions.withdraw(dict(arguments.as_wire())), Action.WITHDRAW
        )

    async def agent_history_events(
        self, context: CallContext, arguments: management.AgentHistoryEventsDTO
    ) -> ActionOutcome:
        """查询历史事件。"""
        return as_outcome(
            self._managed_agents.history_events(self._caller(context), arguments),
            Action.AGENT_HISTORY_EVENTS,
        )

    async def agent_history_iteration(
        self, context: CallContext, arguments: management.AgentHistoryIterationDTO
    ) -> ActionOutcome:
        """查询历史迭代。"""
        return as_outcome(
            self._managed_agents.history_iteration(self._caller(context), arguments),
            Action.AGENT_HISTORY_ITERATION,
        )

    async def agent_history_state(
        self, context: CallContext, arguments: management.AgentHistoryStateDTO
    ) -> ActionOutcome:
        """查询历史状态。"""
        return as_outcome(
            self._managed_agents.history_state(self._caller(context), arguments),
            Action.AGENT_HISTORY_STATE,
        )

    async def agent_history_turn(
        self, context: CallContext, arguments: management.AgentHistoryTurnDTO
    ) -> ActionOutcome:
        """查询历史轮次。"""
        return as_outcome(
            self._managed_agents.history_turn(self._caller(context), arguments),
            Action.AGENT_HISTORY_TURN,
        )

    async def agent_turn_abort(
        self, context: CallContext, arguments: management.AgentTurnAbortDTO
    ) -> ActionOutcome:
        """终止轮次。"""
        return as_outcome(
            self._managed_agents.turn_abort(self._caller(context), arguments),
            Action.AGENT_TURN_ABORT,
        )

    async def agent_turn_completion(
        self, context: CallContext, arguments: management.AgentTurnCompletionDTO
    ) -> ActionOutcome:
        """提交轮次完成回执。"""
        return as_outcome(
            self._managed_agents.turn_completion(self._caller(context), arguments),
            Action.AGENT_TURN_COMPLETION,
        )

    async def agent_turn_pause(
        self, context: CallContext, arguments: management.AgentTurnPauseDTO
    ) -> ActionOutcome:
        """暂停轮次。"""
        return as_outcome(
            self._managed_agents.turn_pause(self._caller(context), arguments),
            Action.AGENT_TURN_PAUSE,
        )

    async def agent_turn_resume(
        self, context: CallContext, arguments: management.AgentTurnResumeDTO
    ) -> ActionOutcome:
        """继续轮次。"""
        return as_outcome(
            self._managed_agents.turn_resume(self._caller(context), arguments),
            Action.AGENT_TURN_RESUME,
        )
