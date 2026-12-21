"""Agent 管理与生命周期控制的薄门面。"""

from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.entity.agent import (
    AdmitInputDTO,
    AgentBranchConfigurationInputDTO,
    AgentBranchConfigureInputDTO,
    AgentBranchCreateInputDTO,
    AgentConfigureInputDTO,
    AgentCreateInputDTO,
    AgentExecutionConfigureInputDTO,
    AgentGetInputDTO,
    AgentRetireInputDTO,
    AgentStartInputDTO,
    AgentStopInputDTO,
    WithdrawInputDTO,
)
from ghrah.entity.common import InputDTO
from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class AgentFacade:
    """转调 Agent 受管 Provider 与接纳服务，不在这里实现管理规则。"""

    def __init__(
        self,
        *,
        identities: Any,
        config: dict[str, Any],
        service: str,
        agent_provider: Any,
        admissions: Any,
    ) -> None:
        """注入身份许可、管理员配置、Agent Provider 与接纳服务。"""
        self._identities = identities
        self._administrator = config["administrator"]
        self._service = service
        self._agent_provider = agent_provider
        self._admissions = admissions

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出 Agent 管理与控制动作路由。"""
        return (
            RouteSpec(Action.AGENT_CREATE, AgentCreateInputDTO, self.agent_create),
            RouteSpec(Action.AGENT_GET, AgentGetInputDTO, self.agent_get),
            RouteSpec(Action.AGENT_CONFIGURE, AgentConfigureInputDTO, self.agent_configure),
            RouteSpec(
                Action.AGENT_EXECUTION_CONFIGURE,
                AgentExecutionConfigureInputDTO,
                self.agent_execution_configure,
            ),
            RouteSpec(
                Action.AGENT_BRANCH_CREATE, AgentBranchCreateInputDTO, self.agent_branch_create
            ),
            RouteSpec(
                Action.AGENT_BRANCH_CONFIGURATION,
                AgentBranchConfigurationInputDTO,
                self.agent_branch_configuration,
            ),
            RouteSpec(
                Action.AGENT_BRANCH_CONFIGURE,
                AgentBranchConfigureInputDTO,
                self.agent_branch_configure,
            ),
            RouteSpec(Action.AGENT_START, AgentStartInputDTO, self.agent_start),
            RouteSpec(Action.AGENT_STOP, AgentStopInputDTO, self.agent_stop),
            RouteSpec(Action.AGENT_RETIRE, AgentRetireInputDTO, self.agent_retire),
            RouteSpec(Action.ADMIT, AdmitInputDTO, self.admit),
            RouteSpec(Action.WITHDRAW, WithdrawInputDTO, self.withdraw),
        )

    async def _managed(self, action: Action, context: CallContext, arguments: InputDTO):
        try:
            grant = self._identities.grant(context.principal, "system", self._service)
        except ValueError as exc:
            raise CoreError("ACCESS_DENIED", str(exc)) from exc
        permissions = set(grant["allowed_actions"])
        result = await self._agent_provider.invoke(
            context.principal, action.value, dict(arguments.as_wire()), permissions=permissions
        )
        return as_outcome(result)

    def _require_admin(self, context: CallContext) -> None:
        if context.principal != self._administrator:
            raise CoreError("ACCESS_DENIED", "需要系统管理权限")

    async def agent_create(
        self, context: CallContext, arguments: AgentCreateInputDTO
    ) -> ActionOutcome:
        """创建一个受管 Agent。"""
        return await self._managed(Action.AGENT_CREATE, context, arguments)

    async def agent_get(self, context: CallContext, arguments: AgentGetInputDTO) -> ActionOutcome:
        """读取一个受管 Agent。"""
        return await self._managed(Action.AGENT_GET, context, arguments)

    async def agent_configure(
        self, context: CallContext, arguments: AgentConfigureInputDTO
    ) -> ActionOutcome:
        """修改 Agent 基础配置。"""
        return await self._managed(Action.AGENT_CONFIGURE, context, arguments)

    async def agent_execution_configure(
        self, context: CallContext, arguments: AgentExecutionConfigureInputDTO
    ) -> ActionOutcome:
        """修改 Agent 执行配置。"""
        return await self._managed(Action.AGENT_EXECUTION_CONFIGURE, context, arguments)

    async def agent_branch_create(
        self, context: CallContext, arguments: AgentBranchCreateInputDTO
    ) -> ActionOutcome:
        """为 Agent 创建分支。"""
        return await self._managed(Action.AGENT_BRANCH_CREATE, context, arguments)

    async def agent_branch_configuration(
        self, context: CallContext, arguments: AgentBranchConfigurationInputDTO
    ) -> ActionOutcome:
        """读取 Agent 分支配置。"""
        return await self._managed(Action.AGENT_BRANCH_CONFIGURATION, context, arguments)

    async def agent_branch_configure(
        self, context: CallContext, arguments: AgentBranchConfigureInputDTO
    ) -> ActionOutcome:
        """修改 Agent 分支配置。"""
        return await self._managed(Action.AGENT_BRANCH_CONFIGURE, context, arguments)

    async def agent_start(
        self, context: CallContext, arguments: AgentStartInputDTO
    ) -> ActionOutcome:
        """启动一个受管 Agent。"""
        return await self._managed(Action.AGENT_START, context, arguments)

    async def agent_stop(self, context: CallContext, arguments: AgentStopInputDTO) -> ActionOutcome:
        """停止一个受管 Agent。"""
        return await self._managed(Action.AGENT_STOP, context, arguments)

    async def agent_retire(
        self, context: CallContext, arguments: AgentRetireInputDTO
    ) -> ActionOutcome:
        """退役一个受管 Agent。"""
        return await self._managed(Action.AGENT_RETIRE, context, arguments)

    async def admit(self, context: CallContext, arguments: AdmitInputDTO) -> ActionOutcome:
        """由系统管理员接纳一个 Agent 实例。"""
        self._require_admin(context)
        return as_outcome(await self._admissions.admit(dict(arguments.as_wire())))

    async def withdraw(self, context: CallContext, arguments: WithdrawInputDTO) -> ActionOutcome:
        """由系统管理员撤回一个 Agent 实例。"""
        self._require_admin(context)
        return as_outcome(await self._admissions.withdraw(dict(arguments.as_wire())))
