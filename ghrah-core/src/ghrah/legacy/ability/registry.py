"""登记预装和受托组件的能力定义，并跟踪活动执行器。"""

import asyncio
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ghrah.legacy.ability.catalog import AbilityCatalog
from ghrah.legacy.ability.declarations import (
    ComponentAbility,
    OperationContract,
    prepare_component,
    prepare_local,
    read_component,
)
from ghrah.legacy.ability.delegation import DefinitionDelegation
from ghrah.legacy.ability.host import (
    AbilityHost,
    CallbackHost,
    ComponentExecute,
    ComponentPlan,
    HostCall,
    HostOffer,
)
from ghrah.legacy.ability.package.definition import AbilityDefinition
from ghrah.legacy.ability.package.sources import PackageVersion, capture_packages
from ghrah.legacy.ability.records import JsonValue, ToolRef, encode_payload_json
from ghrah.legacy.ability.requests import OPERATION_REQUEST, check_ruling
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import DirectPlan, ExecutionPlan
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier


@dataclass(frozen=True, slots=True)
class ExecutorInstance:
    """由受信接入层确认的组件主体、内核域和接纳代次。"""

    principal: str
    domain_id: str
    generation: int

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, str) or not value for value in (self.principal, self.domain_id)
        ):
            raise CoreError("INVALID_ARGUMENT", "执行器实例身份无效")
        if type(self.generation) is not int or self.generation <= 0:
            raise CoreError("INVALID_ARGUMENT", "执行器接纳代次必须为正数")


@dataclass(frozen=True, slots=True)
class HostRoute:
    """一次解析固定的宿主及其运行代次。"""

    instance: ExecutorInstance
    host: AbilityHost
    plan: ComponentPlan | None


@dataclass(frozen=True, slots=True)
class Publication:
    """活动实例当前的供给修订和本次是否发生切换。"""

    revision: int
    changed: bool


class AbilityRegistry:
    """分别登记发行版核定的定义和组件当前的执行端口。"""

    def __init__(self, catalog: AbilityCatalog) -> None:
        self._catalog = catalog
        self._reserved: set[str] | None = None
        self._delegations: dict[str, DefinitionDelegation] = {}
        self._verified: dict[ExecutorInstance, set[tuple[str, str]]] = {}
        self._definitions: dict[ToolRef, OperationContract] = {}
        self._versions: dict[tuple[str, str], PackageVersion] = {}
        self._sources: dict[tuple[str, str], ComponentAbility] = {}
        self._admitted: dict[str, tuple[ExecutorInstance, bool]] = {}
        self._executors: dict[ToolRef, HostRoute] = {}
        self._revisions: dict[ExecutorInstance, int] = {}

    def declare(
        self, source: ComponentAbility, raw: bytes, *, definition_path: Path | None = None
    ) -> bool:
        """按发行版核定的摘要登记 Ability YAML，原样重复登记返回 False。"""
        digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"
        if digest != source.digest:
            raise CoreError("ACCESS_DENIED", "能力定义与发行版核定摘要不符")
        return self._install(source, read_component(raw, source.package), definition_path)

    register_definition = declare

    def delegate(self, principal: str, scope: DefinitionDelegation) -> None:
        """受信装配预先委派命名范围，尚未接纳实例或开放路由。"""
        if not principal or principal.startswith("local:") or principal in self._delegations:
            raise CoreError("INVALID_ARGUMENT", "定义委派主体无效或重复")
        self._delegations[principal] = scope

    def declare_delegated(self, instance: ExecutorInstance, data: dict) -> dict:
        """由已接纳的外部实例登记一个版本，发布实现仍需单独授权。"""
        scope = self._delegations.get(instance.principal)
        if scope is None or self.admitted(instance.principal) != instance:
            raise CoreError("ACCESS_DENIED", "实例没有当前定义登记权")
        source, definition = scope.prepare(instance.principal, data)
        changed = self._install(source, definition, None)
        self._verified.setdefault(instance, set()).add((source.package, source.version))
        return {
            "package": source.package,
            "version": source.version,
            "digest": source.digest,
            "changed": changed,
        }

    def _install(
        self, source: ComponentAbility, definition: AbilityDefinition, definition_path: Path | None
    ) -> bool:
        if self._reserved is None:
            self._reserved = {row.full_name for row in capture_packages(None)[1]}
        if source.package in self._reserved:
            raise CoreError("ACCESS_DENIED", "组件不能认领 Core 内建包身份")
        package, fingerprint, definitions, row = prepare_component(
            source, definition, definition_path
        )
        if self._catalog.has_version(source.package, source.version) and (
            self._catalog.version_digest(source.package, source.version) != fingerprint
        ):
            raise CoreError("ABILITY_VERSION_CONFLICT", "同版本已有不同的能力来源或定义")
        installed = self._catalog.install(package, digest=fingerprint)
        activated = not definitions.keys() <= self._definitions.keys()
        self._definitions.update(definitions)
        self._versions[(source.package, source.version)] = row
        self._sources[(source.package, source.version)] = source
        return installed or activated

    def declare_local(
        self,
        rows: Mapping[tuple[str, str], PackageVersion],
        offers: Mapping[str, HostOffer],
        *,
        dispatch: tuple[ToolRef, ...] = (),
    ) -> None:
        """接纳本地装配核准的完整声明，所有候选通过后再更新索引。"""
        pending = prepare_local(self._catalog, rows, offers, dispatch)
        for ref, item in pending.items():
            existing = self._definitions.get(ref)
            if existing and (existing.principal, existing.contract) != (
                item.principal,
                item.contract,
            ):
                raise CoreError("ABILITY_VERSION_CONFLICT", "成员已有其他来源")
        self._definitions.update(pending)

    def remove_local(self, instance: ExecutorInstance) -> None:
        """在关闭本地装配时移除该代本地声明，保留接纳代次。"""
        previous = self._admitted.get(instance.principal)
        if not previous or previous[0] != instance or not instance.principal.startswith("local:"):
            return
        refs = [
            ref
            for ref, item in self._definitions.items()
            if item.local and item.principal == instance.principal
        ]
        if refs:
            self.withdraw(instance)
            for ref in refs:
                del self._definitions[ref]

    def next_instance(self, principal: str, domain: str) -> ExecutorInstance:
        """为受信的进程内装配分配后继代次。"""
        previous = self._admitted.get(principal)
        return ExecutorInstance(principal, domain, previous[0].generation + 1 if previous else 1)

    def versions(self) -> tuple[PackageVersion, ...]:
        """读取受信组件交付的完整能力包供目录呈现。"""
        return tuple(self._versions.values())

    def version(self, package: str, version: str) -> PackageVersion | None:
        """读取精确组件版本，与执行器代次无关。"""
        return self._versions.get((package, version))

    def _known(self, principal: str) -> bool:
        return principal in self._delegations or any(
            item.principal == principal for item in self._definitions.values()
        )

    def admit(self, instance: ExecutorInstance) -> bool:
        """由受信生命周期入口接纳当前实例，并撤下被替换的执行器。"""
        if not self._known(instance.principal):
            raise CoreError("ACCESS_DENIED", "执行器主体未获发行版核定")
        previous = self._admitted.get(instance.principal)
        if previous is not None and instance.generation <= previous[0].generation:
            if previous == (instance, True):
                return False
            raise CoreError("STALE_REFERENCE", "执行器接纳代次已失效")
        if previous is not None:
            self.withdraw(previous[0])
        self._admitted[instance.principal] = (instance, True)
        self._revisions[instance] = 0
        return True

    def admitted(self, principal: str) -> ExecutorInstance | None:
        """读取当前获接纳的进程实例，供 Kernel 登记入口校验调用域。"""
        current = self._admitted.get(principal)
        return current[0] if current is not None and current[1] else None

    def register(
        self,
        instance: ExecutorInstance,
        contract: str,
        refs: tuple[ToolRef, ...],
        execute: ComponentExecute,
        plan: ComponentPlan | None = None,
    ) -> bool:
        """登记已接纳实例的精确成员与执行动作，重试复用原执行器。"""
        if not callable(execute) or not refs:
            raise CoreError("INVALID_ARGUMENT", "执行器成员或动作无效")
        host = CallbackHost(HostOffer(contract, refs), execute)
        self._validate(instance, host.offer, plan)
        # 旧 Kernel 端口允许分批增量注册，重复注册沿用原绑定。
        added = set(refs) - self._executors.keys()
        if not added:
            return False
        self._executors.update(dict.fromkeys(added, HostRoute(instance, host, plan)))
        self._revisions[instance] += 1
        return True

    def _validate(
        self, instance: ExecutorInstance, offer: HostOffer, plan: ComponentPlan | None
    ) -> None:
        if self.admitted(instance.principal) != instance:
            raise CoreError("ACCESS_DENIED", "执行器实例未获接纳或已撤回")
        if not isinstance(offer, HostOffer) or (plan is not None and not callable(plan)):
            raise CoreError("INVALID_ARGUMENT", "宿主声明或规划入口无效")
        if len(set(offer.refs)) != len(offer.refs):
            raise CoreError("INVALID_ARGUMENT", "执行器成员重复")
        scope = self._delegations.get(instance.principal)
        if scope and scope.contract != offer.contract:
            raise CoreError("ACCESS_DENIED", "执行器与委派契约不符")
        if (
            not offer.refs
            and not scope
            and not any(
                (item.principal, item.contract) == (instance.principal, offer.contract)
                for item in self._definitions.values()
            )
        ):
            raise CoreError("ACCESS_DENIED", "空供给也必须属于已核定的宿主契约")
        for ref in offer.refs:
            if scope and (ref.package, ref.version) not in self._verified.get(instance, ()):
                raise CoreError("ACCESS_DENIED", "当前实例尚未核验该能力定义")
            item = self._definitions.get(ref)
            if item is None or (item.principal, item.contract) != (
                instance.principal,
                offer.contract,
            ):
                raise CoreError("ACCESS_DENIED", "执行器与能力定义核定的宿主不匹配")
            if self.requires_plan(ref) and plan is None:
                raise CoreError("INVALID_ARGUMENT", "受管成员缺少执行前计划入口")

    def revision(self, instance: ExecutorInstance) -> int:
        """读取接纳内的修订，失效实例不能借新实例的修订继续发布。"""
        if instance not in self._revisions:
            raise CoreError("ACCESS_DENIED", "宿主实例未获接纳或已撤回")
        return self._revisions[instance]

    def publish(
        self,
        instance: ExecutorInstance,
        host: AbilityHost,
        *,
        expected_revision: int,
        plan: ComponentPlan | None = None,
    ) -> Publication:
        """核对预期修订并原子替换完整供给，原宿主保留的成员沿用原路由。"""
        self.revision(instance)
        if type(expected_revision) is not int or expected_revision < 0:
            raise CoreError("INVALID_ARGUMENT", "供给修订必须为非负整数")
        if not callable(getattr(host, "describe", None)) or not callable(
            getattr(host, "invoke", None)
        ):
            raise CoreError("INVALID_ARGUMENT", "宿主接口不完整")
        offer = host.describe()
        # describe 可能触发生命周期回调，返回后重新核对接纳和修订。
        self._validate(instance, offer, plan)
        current = self.revision(instance)
        if expected_revision != current:
            raise CoreError("STALE_REFERENCE", "宿主供给修订已改变")
        retained = {
            ref: route for ref, route in self._executors.items() if route.instance != instance
        }
        replacement = HostRoute(instance, host, plan)
        for ref in offer.refs:
            old = self._executors.get(ref)
            retained[ref] = (
                old
                if old and old.instance == instance and old.host is host and old.plan is plan
                else replacement
            )
        if len(retained) == len(self._executors) and all(
            self._executors.get(ref) is route for ref, route in retained.items()
        ):
            return Publication(current, False)
        self._executors = retained
        self._revisions[instance] = current + 1
        return Publication(current + 1, True)

    def resolve(self, ref: ToolRef) -> HostRoute:
        """按精确版本解析，禁止转投其他宿主或本地处理器。"""
        route = self._executors.get(ref)
        if route is None or not self.permitted(ref):
            raise CoreError("TOOL_UNAVAILABLE", "组件工具当前没有执行器")
        return route

    def withdraw(self, instance: ExecutorInstance) -> bool:
        """撤回精确实例的所有执行器，保留能力声明与已记录的代次。"""
        previous = self._admitted.get(instance.principal)
        if previous is None:
            if not self._known(instance.principal):
                return False
        elif instance.generation < previous[0].generation or (
            instance.generation == previous[0].generation and previous != (instance, True)
        ):
            return False
        if previous:
            self._revisions.pop(previous[0], None)
            self._verified.pop(previous[0], None)
        self._admitted[instance.principal] = (instance, False)
        self._executors = {
            ref: route
            for ref, route in self._executors.items()
            if route.instance.principal != instance.principal
        }
        return True

    def declares(self, ref: ToolRef) -> bool:
        """检查组件成员的受管定义在当前装配中是否有效。"""
        return ref in self._definitions

    def local_online(self, ref: ToolRef) -> bool:
        """仅在本地宿主在线时保留原进程内 SDK 入口。"""
        return self.online(ref) and self._definitions[ref].local

    def online(self, ref: ToolRef) -> bool:
        """检查精确成员是否有活动执行器。"""
        return ref in self._executors and self.permitted(ref)

    def permitted(self, ref: ToolRef) -> bool:
        """受托服务的发布不直接授予副作用执行权。"""
        item = self._definitions.get(ref)
        if item is None or item.principal not in self._delegations:
            return True
        return self._catalog.host_enabled(item.principal, item.contract) and (
            not item.effectful
            or self._catalog.host_enabled(item.principal, item.contract, ref.package, ref.version)
        )

    def configure_host(
        self, principal: str, contract: str, enabled: bool, effects_for: dict | None
    ) -> bool:
        """仅由 Core 管理端启停受托宿主，或核准其指定包版本的副作用。"""
        if (
            not isinstance(principal, str)
            or not isinstance(contract, str)
            or type(enabled) is not bool
        ):
            raise CoreError("INVALID_ARGUMENT", "宿主配置无效")
        scope = self._delegations.get(principal)
        if scope is None or scope.contract != contract:
            raise CoreError("ACCESS_DENIED", "不是当前可管理的受托宿主")
        package = version = ""
        if effects_for is not None:
            if not isinstance(effects_for, dict) or effects_for.keys() != {"package", "version"}:
                raise CoreError("INVALID_ARGUMENT", "须指定精确的副作用包版本")
            package, version = effects_for["package"], effects_for["version"]
            ToolRef(package, version, "profile")
            source = self._sources.get((package, version))
            if not source or source.principal != principal or not source.requests:
                raise CoreError("ACCESS_DENIED", "该版本没有可由此宿主管理的副作用")
        return self._catalog.set_host_enabled(principal, contract, package, version, enabled)

    def component_hosts(self) -> dict[str, dict]:
        """读取服务主体及其执行范围。已接纳与已发布分别统计。"""
        hosts = {}
        for source in self._sources.values():
            hosts[source.principal] = {"contract": source.contract, "kind": "component"}
        for principal, scope in self._delegations.items():
            hosts[principal] = {
                "contract": scope.contract,
                "kind": "delegated",
                "enabled": self._catalog.host_enabled(principal, scope.contract),
                "namespaces": sorted(scope.namespaces),
                "packages": sorted(scope.packages),
            }
        for principal, host in hosts.items():
            host.update(
                principal=principal, online=self.admitted(principal) is not None, published=0
            )
        for route in self._executors.values():
            if route.instance.principal in hosts:
                hosts[route.instance.principal]["published"] += 1
        return hosts

    def component_policy(self, package: str, version: str) -> dict | None:
        """读取指定组件版本的来源及受托效果，独立于宿主总开关。"""
        source = self._sources.get((package, version))
        if source is None:
            return None
        owner = source.principal
        if owner not in self._delegations or not source.requests:
            return {"host": owner}
        definition = self._versions[package, version].definition
        assert definition is not None
        return {
            "host": owner,
            "effects": {
                member: list(definition.operations[member].effects) for member, _ in source.requests
            },
            "effects_enabled": self._catalog.host_enabled(owner, source.contract, package, version),
        }

    def permits_turn_completion(self, ref: ToolRef) -> bool:
        """只允许发行配置明确核准的成员代表本次调用请求完成。"""
        item = self._definitions.get(ref)
        return item is not None and item.turn_completion

    def approval_kind(self, ref: ToolRef) -> str | None:
        """读取 Core 核定的审批类别，不依赖执行器在线状态。"""
        item = self._definitions.get(ref)
        return item.approval_kind if item else None

    def request_kind(self, ref: ToolRef) -> str | None:
        """返回受信装配为主动申请成员指定的等待类型。"""
        item = self._definitions.get(ref)
        return item.request_kind if item else None

    def effectful(self, ref: ToolRef) -> bool:
        """按登记契约判断派发后的效果风险，独立于是否取得人工答复。"""
        item = self._definitions.get(ref)
        return item is not None and (item.effectful or item.dispatch)

    def requires_plan(self, ref: ToolRef) -> bool:
        """旧审批与主动申请都需要宿主在执行前试算。"""
        return self.approval_kind(ref) is not None or self.request_kind(ref) is not None

    async def plan(
        self, ref: ToolRef, address: ManagedCallAddress, arguments: dict[str, JsonValue]
    ) -> dict:
        """请求试算并核对计划回执，保持原逻辑调用地址。"""
        route = self.resolve(ref)
        if route.plan is None or not self.requires_plan(ref):
            raise CoreError("TOOL_UNAVAILABLE", "组件工具当前没有计划入口")
        try:
            result = await route.plan(ref, address, arguments)
        except TimeoutError as exc:
            raise CoreError("TOOL_TIMEOUT", "组件规划超时") from exc
        self._require_current(ref, route)
        if not isinstance(result, dict):
            raise CoreError("INVALID_TOOL_OUTPUT", "执行器计划必须是 JSON 对象")
        kind = self.request_kind(ref)
        if kind is not None:
            ruling = check_ruling(result, generic=kind == OPERATION_REQUEST)
            if kind == OPERATION_REQUEST and ruling.get("requestable"):
                # 身份与效果取自核定的来源和定义，不接受执行器代填。
                definition = self._versions[ref.package, ref.version].definition
                assert definition is not None
                plan = {
                    **ruling["plan"],
                    "principal": route.instance.principal,
                    "operation": f"{ref.package}@{ref.version}/{ref.member}",
                    "effects": list(definition.operations[ref.member].effects),
                }
                return {**ruling, "plan": plan}
            return ruling
        identifier(result.get("plan_id"), "工具计划标识")
        return result

    async def execute(
        self,
        ref: ToolRef,
        address: ManagedCallAddress,
        arguments: dict[str, JsonValue],
        *,
        approval: ExecutionPlan | None,
        authorize: Callable[[], None],
        tool_call_id: str | None = None,
    ) -> JsonValue:
        """把受信调用地址和业务参数分别交给精确实例，核验结果及代次。"""
        route = self.resolve(ref)
        definition = self._definitions[ref]
        if isinstance(approval, DirectPlan) and definition.request_kind is None:
            raise CoreError("ACCESS_DENIED", "当前成员不能按直接执行计划派发")
        if self.requires_plan(ref) and approval is None:
            raise CoreError("APPROVAL_REQUIRED", "组件工具缺少原调用批准")
        payload = json.loads(encode_payload_json(arguments))

        def check_dispatch() -> None:
            authorize()
            self._require_current(ref, route)

        check_dispatch()
        effectful = self.effectful(ref)
        try:
            async with asyncio.timeout(definition.timeout):
                result = await route.host.invoke(
                    HostCall(
                        ref, address, payload, check_dispatch, approval, tool_call_id=tool_call_id
                    )
                )
        except Exception as exc:
            self._require_current(ref, route, effectful=effectful)
            if isinstance(exc, CoreError):
                raise
            if isinstance(exc, TimeoutError):
                code = "TOOL_EFFECT_UNKNOWN" if definition.effectful else "TOOL_TIMEOUT"
                raise CoreError(code, "组件工具执行超时", effect_unknown=effectful) from exc
            raise CoreError("TOOL_FAILED", "组件工具执行失败", effect_unknown=effectful) from exc
        self._require_current(ref, route, effectful=effectful)
        try:
            result = json.loads(encode_payload_json(result))
            if not definition.output.is_valid(result):
                raise CoreError("INVALID_TOOL_OUTPUT", "组件工具结果与登记契约不符")
        except CoreError as exc:
            if effectful:
                raise CoreError("TOOL_EFFECT_UNKNOWN", "工具没有可核验的效果回执") from exc
            raise
        return result

    def _require_current(self, ref: ToolRef, route: HostRoute, *, effectful: bool = False) -> None:
        if self._executors.get(ref) is not route or not self.permitted(ref):
            if effectful:
                raise CoreError("TOOL_EFFECT_UNKNOWN", "执行期间宿主已撤回，效果无法核验")
            raise CoreError("TOOL_UNAVAILABLE", "组件工具的执行器已被撤回或替换")
