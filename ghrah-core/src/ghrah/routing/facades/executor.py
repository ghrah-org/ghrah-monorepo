"""执行器登记、接纳与撤回的薄门面。"""

from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.entity.executor import (
    AdmitExecutorDTO,
    RegisterExecutorDTO,
    WithdrawExecutorDTO,
)
from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import vo_outcome
from ghrah.routing.routes import RouteSpec


class ExecutorFacade:
    """仅把执行器协议动作转交给已有执行器注册表。"""

    def __init__(self, registry: Any, config: dict[str, Any]) -> None:
        """注入执行器注册表与管理员配置。"""
        self._registry = registry
        self._administrator = config["administrator"]

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出执行器相关动作路由。"""
        return (
            RouteSpec(Action.REGISTER_EXECUTOR, RegisterExecutorDTO, self.register_executor),
            RouteSpec(Action.ADMIT_EXECUTOR, AdmitExecutorDTO, self.admit_executor),
            RouteSpec(Action.WITHDRAW_EXECUTOR, WithdrawExecutorDTO, self.withdraw_executor),
        )

    async def register_executor(
        self, context: CallContext, arguments: RegisterExecutorDTO
    ) -> ActionOutcome:
        """从受信调用上下文登记当前执行器句柄。"""
        changed = await self._registry.register(context, dict(arguments.as_wire()))
        return vo_outcome(Action.REGISTER_EXECUTOR, {"changed": changed})

    def _require_admin(self, context: CallContext) -> None:
        if context.principal != self._administrator:
            raise CoreError("ACCESS_DENIED", "需要系统管理权限")

    async def admit_executor(
        self, context: CallContext, arguments: AdmitExecutorDTO
    ) -> ActionOutcome:
        """接纳一个已配置的执行器实例。"""
        self._require_admin(context)
        changed = self._registry.lifecycle(Action.ADMIT_EXECUTOR.value, dict(arguments.as_wire()))
        return vo_outcome(Action.ADMIT_EXECUTOR, {"changed": changed})

    async def withdraw_executor(
        self, context: CallContext, arguments: WithdrawExecutorDTO
    ) -> ActionOutcome:
        """撤回一个执行器实例的接纳。"""
        self._require_admin(context)
        changed = self._registry.lifecycle(
            Action.WITHDRAW_EXECUTOR.value, dict(arguments.as_wire())
        )
        return vo_outcome(Action.WITHDRAW_EXECUTOR, {"changed": changed})
