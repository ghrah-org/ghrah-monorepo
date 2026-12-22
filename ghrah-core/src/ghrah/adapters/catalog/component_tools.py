"""把受信组件目录翻译为 Core 执行器目录端口。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ghrah.entity import (
    ApprovalGrant,
    ExecutionRequest,
    ExecutorInstance,
    ManagedAddress,
    PlanRequest,
    PublisherPackage,
    ToolReference,
)
from ghrah.entity.executor import (
    DeclarationResult,
    DelegationScope,
    DirectExecutionPlan,
    RegistrationResult,
)
from ghrah.legacy.ability.component_tools import (
    ComponentAbility,
    ComponentTools,
)
from ghrah.legacy.ability.component_tools import ExecutorInstance as ComponentInstance
from ghrah.legacy.ability.delegation import DefinitionDelegation
from ghrah.legacy.ability.host import ComponentExecute, ComponentPlan, HostCall, HostOffer
from ghrah.legacy.ability.records import JsonValue as ComponentJsonValue
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import DirectPlan, ExecutionPlan
from ghrah.ports.executor import (
    ExecuteCallback,
    PlanCallback,
)


def _to_native_instance(instance: ExecutorInstance) -> ComponentInstance:
    return ComponentInstance(instance.principal, instance.domain_id, instance.generation)


def _to_entity_instance(instance: ComponentInstance) -> ExecutorInstance:
    return ExecutorInstance(instance.principal, instance.domain_id, instance.generation)


def _to_native_ref(ref: ToolReference) -> ToolRef:
    return ToolRef(ref.package, ref.version, ref.member)


def _to_entity_address(address: ManagedCallAddress) -> ManagedAddress:
    return ManagedAddress(
        agent_id=address.agent_id,
        instance_id=address.instance_id,
        room_id=address.room_id,
        branch_id=address.branch_id,
        delivery_id=address.delivery_id,
        turn_id=address.turn_id,
        generation=address.generation,
        model_step=address.model_step,
        position=address.position,
        binding_id=address.binding_id,
    )


def _to_entity_ref(ref: ToolRef) -> ToolReference:
    return ToolReference(ref.package, ref.version, ref.member)


def _to_entity_grant(grant: ExecutionPlan) -> ApprovalGrant | DirectExecutionPlan:
    if isinstance(grant, DirectPlan):
        return DirectExecutionPlan(grant.plan_id)
    return ApprovalGrant(grant.plan_id, grant.expires_at)


def _wrap_execute(callback: ExecuteCallback) -> Callable[..., Awaitable[ComponentJsonValue]]:
    async def execute(
        ref: ToolRef,
        address: ManagedCallAddress,
        arguments: dict,
        approval: ExecutionPlan | None,
        authorize: Callable[[], None],
    ) -> ComponentJsonValue:
        request = ExecutionRequest(
            tool=_to_entity_ref(ref),
            address=_to_entity_address(address),
            arguments=arguments,
            approval=_to_entity_grant(approval) if approval is not None else None,
            authorize=authorize,
        )
        return await callback(request)

    return execute


def _wrap_plan(callback: PlanCallback) -> Callable[..., Awaitable[dict]]:
    async def plan(ref: ToolRef, address: ManagedCallAddress, arguments: dict) -> dict:
        request = PlanRequest(
            tool=_to_entity_ref(ref),
            address=_to_entity_address(address),
            arguments=arguments,
        )
        return cast(dict, await callback(request))

    return plan


@dataclass(slots=True)
class _Publication:
    """向目录暴露稳定的宿主和规划回调，供保留成员继续完成在途调用。"""

    tools: ComponentTools
    instance: ComponentInstance
    offer: HostOffer
    execute: ComponentExecute
    plan: ComponentPlan

    @property
    def refs(self) -> tuple[ToolReference, ...]:
        """从已提交的宿主供给派生成员引用。"""
        return tuple(_to_entity_ref(ref) for ref in self.offer.refs)

    def describe(self) -> HostOffer:
        """供目录同步核验本次供给。"""
        return self.offer

    async def invoke(self, call: HostCall) -> ComponentJsonValue:
        """传递领取地址与目录提供的派发前复核回调。"""
        return await self.execute(
            call.ref, call.address, call.arguments, call.approval, call.authorize
        )

    def publish(
        self, refs: tuple[ToolReference, ...], expected_revision: int
    ) -> RegistrationResult:
        """在同步目录校验期间提供候选集合，失败时恢复先前集合。"""
        previous = self.offer
        self.offer = HostOffer(previous.contract, tuple(_to_native_ref(ref) for ref in refs))
        try:
            result = self.tools.publish(
                self.instance, self, plan=self.plan, expected_revision=expected_revision
            )
        except Exception:
            self.offer = previous
            raise
        return RegistrationResult(result.changed, result.revision)


class ComponentToolsCatalog:
    """受信组件目录端口适配器；组件回调在这里翻译成中性执行请求。"""

    def __init__(self, tools: ComponentTools) -> None:
        """绑定已有受信组件目录。"""
        self._tools = tools

    def admitted(self, principal: str) -> ExecutorInstance | None:
        """读取当前获接纳的执行器实例。"""
        instance = self._tools.admitted(principal)
        return _to_entity_instance(instance) if instance is not None else None

    def delegate(self, principal: str, contract: str, scope: DelegationScope) -> None:
        """向同一目录委派发行方核定的命名范围。"""
        self._tools.delegate(
            principal, DefinitionDelegation(contract, scope.namespaces, scope.packages)
        )

    def declare(self, instance: ExecutorInstance, definition: dict) -> DeclarationResult:
        """仅转交声明数据，来源与摘要由目录确定。"""
        return DeclarationResult(
            **self._tools.declare_delegated(_to_native_instance(instance), definition)
        )

    def revision(self, instance: ExecutorInstance) -> int:
        """从目录读取当前接纳代次的修订。"""
        return self._tools.revision(_to_native_instance(instance))

    def bind(
        self,
        instance: ExecutorInstance,
        contract: str,
        execute: ExecuteCallback,
        plan: PlanCallback,
    ) -> _Publication:
        """为整组发布固定宿主身份、执行与规划回调。"""
        return _Publication(
            self._tools,
            _to_native_instance(instance),
            HostOffer(contract, ()),
            _wrap_execute(execute),
            _wrap_plan(plan),
        )

    def requires_plan(self, ref: ToolReference) -> bool:
        """由目录判断成员是否需要执行前裁定。"""
        return self._tools.requires_plan(_to_native_ref(ref))

    def effectful(self, ref: ToolReference) -> bool:
        """由目录判断已派发调用的副作用风险。"""
        return self._tools.effectful(_to_native_ref(ref))

    def approval_kind(self, ref: ToolReference) -> str | None:
        """读取成员定义的审批类别。"""
        return self._tools.approval_kind(_to_native_ref(ref))

    def register_definition(
        self, principal: str, contract: str, package: PublisherPackage, raw: bytes
    ) -> None:
        """按核定摘要登记组件定义，传入原始路径供目录记录来源。"""
        source = ComponentAbility(
            package.package,
            package.version,
            package.digest,
            principal,
            contract,
            package.readonly,
            package.approvals,
            requests=package.requests,
            turn_completion=package.turn_completion,
        )
        definition = Path(package.definition)
        self._tools.register_definition(source, raw, definition_path=definition)

    def register(
        self,
        instance: ExecutorInstance,
        contract: str,
        refs: tuple[ToolReference, ...],
        execute: ExecuteCallback,
        plan: PlanCallback | None,
    ) -> bool:
        """登记已接纳实例，并把中性回调桥接给组件目录。"""
        return self._tools.register(
            _to_native_instance(instance),
            contract,
            tuple(_to_native_ref(ref) for ref in refs),
            _wrap_execute(execute),
            _wrap_plan(plan) if plan is not None else None,
        )

    def admit(self, instance: ExecutorInstance) -> bool:
        """接纳精确实例。"""
        return self._tools.admit(_to_native_instance(instance))

    def withdraw(self, instance: ExecutorInstance) -> bool:
        """撤回精确实例。"""
        return self._tools.withdraw(_to_native_instance(instance))
