"""执行器登记、接纳与撤回的薄门面。"""

from collections.abc import Callable
from dataclasses import asdict
from typing import Protocol

from ghrah.entity import (
    ActionOutcome,
    CallContext,
    management,
)
from ghrah.entity.executor import (
    AdmitExecutorDTO,
    CallerIdentity,
    DeclarationResult,
    LifecycleCommand,
    PublicationQuery,
    PublicationSnapshot,
    RegisterExecutorCommand,
    RegisterExecutorDTO,
    RegistrationResult,
    WithdrawExecutorDTO,
    registration_command,
)
from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import vo_outcome
from ghrah.routing.routes import RouteSpec


class ExecutorActions(Protocol):
    """执行器路由所需的应用服务接口。"""

    def lifecycle(self, command: LifecycleCommand) -> bool:
        """接纳或撤回指定实例。"""
        ...

    def declare(self, caller: CallerIdentity, contract: str, definition: dict) -> DeclarationResult:
        """按调用主体声明受托定义。"""
        ...

    async def register(
        self, caller: CallerIdentity, command: RegisterExecutorCommand | PublicationQuery
    ) -> RegistrationResult | PublicationSnapshot:
        """登记、发布或查询当前供给。"""
        ...


class ExecutorFacade:
    """将协议上下文和参数投影为执行器服务命令。"""

    def __init__(
        self, service: ExecutorActions, administrator: str, principal: Callable[[str], str]
    ) -> None:
        """注入服务、管理员身份与受信服务名转换。"""
        self._service = service
        self._administrator = administrator
        self._principal = principal

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出执行器相关动作路由。"""
        return (
            RouteSpec(Action.DECLARE_ABILITY, management.DeclareAbilityDTO, self.declare_ability),
            RouteSpec(Action.REGISTER_EXECUTOR, RegisterExecutorDTO, self.register_executor),
            RouteSpec(Action.ADMIT_EXECUTOR, AdmitExecutorDTO, self.admit_executor),
            RouteSpec(Action.WITHDRAW_EXECUTOR, WithdrawExecutorDTO, self.withdraw_executor),
        )

    async def register_executor(
        self, context: CallContext, arguments: RegisterExecutorDTO
    ) -> ActionOutcome:
        """从受信调用上下文登记当前执行器句柄。"""
        caller = CallerIdentity(context.principal, context.caller_domain_id)
        result = await self._service.register(caller, registration_command(arguments.as_wire()))
        return vo_outcome(Action.REGISTER_EXECUTOR, result.as_wire())

    def _lifecycle(
        self,
        context: CallContext,
        action: Action,
        arguments: AdmitExecutorDTO | WithdrawExecutorDTO,
    ) -> ActionOutcome:
        if context.principal != self._administrator:
            raise CoreError("ACCESS_DENIED", "需要系统管理权限")
        command = LifecycleCommand(
            action.value,
            self._principal(arguments.service),
            arguments.domain_id,
            arguments.generation,
        )
        return vo_outcome(action, {"changed": self._service.lifecycle(command)})

    async def admit_executor(
        self, context: CallContext, arguments: AdmitExecutorDTO
    ) -> ActionOutcome:
        """接纳一个已配置的执行器实例。"""
        return self._lifecycle(context, Action.ADMIT_EXECUTOR, arguments)

    async def withdraw_executor(
        self, context: CallContext, arguments: WithdrawExecutorDTO
    ) -> ActionOutcome:
        """撤回一个执行器实例的接纳。"""
        return self._lifecycle(context, Action.WITHDRAW_EXECUTOR, arguments)

    async def declare_ability(
        self, context: CallContext, arguments: management.DeclareAbilityDTO
    ) -> ActionOutcome:
        """声明受托能力。"""
        caller = CallerIdentity(context.principal, context.caller_domain_id)
        result = self._service.declare(caller, arguments.contract, arguments.definition)
        return vo_outcome(
            Action.DECLARE_ABILITY,
            asdict(result),
            "EFFECT_OCCURRED" if result.changed else "NO_EFFECT",
        )
