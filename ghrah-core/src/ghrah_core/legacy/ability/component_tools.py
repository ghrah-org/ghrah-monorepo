"""接纳发行版核定的能力定义，并跟踪受信组件的活动执行器。"""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry

from ghrah_core.legacy.ability.catalog import AbilityCatalog
from ghrah_core.legacy.ability.package.definition import parse_definition
from ghrah_core.legacy.ability.package.digest import tree_digest
from ghrah_core.legacy.ability.package.sources import PackageVersion, capture_packages
from ghrah_core.legacy.ability.records import (
    AbilityPackage,
    JsonValue,
    ToolRef,
    ToolSpec,
    encode_tool_json,
)
from ghrah_core.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah_core.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.validation import identifier


@dataclass(frozen=True, slots=True)
class ComponentAbility:
    """发行版核定的包身份、原始摘要、宿主契约和受管执行方式。"""

    package: str
    version: str
    digest: str
    principal: str
    contract: str
    readonly: tuple[str, ...]
    approvals: tuple[tuple[str, str], ...] = ()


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


type ComponentExecute = Callable[
    [ToolRef, ManagedCallAddress, dict[str, JsonValue], ApprovedPlan | None, Callable[[], None]],
    Awaitable[JsonValue],
]
type ComponentPlan = Callable[[ToolRef, ManagedCallAddress, dict[str, JsonValue]], Awaitable[dict]]


@dataclass(frozen=True, slots=True)
class _Definition:
    principal: str
    contract: str
    output: Draft202012Validator
    timeout: float
    approval_kind: str | None


@dataclass(frozen=True, slots=True)
class _Executor:
    instance: ExecutorInstance
    execute: ComponentExecute
    plan: ComponentPlan | None


class ComponentTools:
    """分别登记发行版核定的定义和组件当前的执行端口。"""

    def __init__(self, catalog: AbilityCatalog) -> None:
        self._catalog = catalog
        self._reserved: set[str] | None = None
        self._definitions: dict[ToolRef, _Definition] = {}
        self._versions: dict[tuple[str, str], PackageVersion] = {}
        self._admitted: dict[str, tuple[ExecutorInstance, bool]] = {}
        self._executors: dict[ToolRef, _Executor] = {}

    def register_definition(
        self, source: ComponentAbility, raw: bytes, *, definition_path: Path | None = None
    ) -> bool:
        """按发行版核定的摘要登记 Ability YAML，原样重复登记返回 False。"""
        digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"
        if digest != source.digest:
            raise CoreError("ACCESS_DENIED", "能力定义与发行版核定摘要不符")
        if self._reserved is None:
            self._reserved = {row.full_name for row in capture_packages(None)[1]}
        if source.package in self._reserved:
            raise CoreError("ACCESS_DENIED", "组件不能认领 Core 内建包身份")
        if not source.principal or not source.contract:
            raise CoreError("INVALID_ARGUMENT", "能力定义缺少执行宿主身份或契约")
        try:
            definition = parse_definition(raw.decode("utf-8"), source=source.package)
        except (ValueError, yaml.YAMLError, TypeError, RecursionError) as exc:
            raise CoreError("INVALID_ARGUMENT", "组件能力定义无效") from exc
        identity = definition.identity
        if (identity.full_name, identity.version) != (source.package, source.version):
            raise CoreError("ACCESS_DENIED", "能力定义与发行版核定的包或版本不符")
        if definition.origin != "source" or identity.namespace == "mcp":
            raise CoreError("ACCESS_DENIED", "组件不能认领 MCP 快照身份")
        specs = [
            ToolSpec(key, op.description, op.input_schema)
            for key, op in definition.operations.items()
            if op.expose
        ]
        specs.extend(ToolSpec(key, skill.description) for key, skill in definition.skills.items())
        definitions = {}
        approved = dict(source.approvals)
        names = (*source.readonly, *(member for member, _ in source.approvals))
        if not names or len(set(names)) != len(names):
            raise CoreError("INVALID_ARGUMENT", "受管成员为空或重复")
        for member in names:
            ref = ToolRef(source.package, source.version, member)
            operation = definition.operations.get(member)
            approval_kind = approved.get(member)
            if member in approved:
                identifier(approval_kind, "审批类型")
            if (
                operation is None
                or not operation.expose
                or operation.mcp is not None
                or bool(operation.effects) != (approval_kind is not None)
                or (
                    approval_kind is not None
                    and operation.permissions.get("require_hitl") is not True
                )
            ):
                raise CoreError("INVALID_ARGUMENT", "成员定义与核定的只读或审批执行方式不符")
            try:
                Draft202012Validator.check_schema(operation.input_schema)
                Draft202012Validator.check_schema(operation.output_schema)
            except SchemaError as exc:
                raise CoreError("INVALID_ARGUMENT", "组件能力成员的输入或结果契约无效") from exc
            definitions[ref] = _Definition(
                source.principal,
                source.contract,
                Draft202012Validator(operation.output_schema, registry=Registry()),
                operation.execution.timeout_ms / 1000,
                approval_kind,
            )
        package = AbilityPackage(source.package, source.version, tuple(specs))
        # Pin 发版确认的原始定义与宿主，目录重开后仍拒绝同版本换内容或换来源。
        binding = json.dumps(
            [
                digest,
                source.principal,
                source.contract,
                sorted(source.readonly),
                sorted(source.approvals),
            ]
        )
        fingerprint = f"sha256:{hashlib.sha256(binding.encode('utf-8')).hexdigest()}"
        if self._catalog.has_version(source.package, source.version) and (
            self._catalog.version_digest(source.package, source.version) != fingerprint
        ):
            raise CoreError("ABILITY_VERSION_CONFLICT", "同版本已有不同的能力来源或定义")
        installed = self._catalog.install(package, digest=fingerprint)
        activated = not definitions.keys() <= self._definitions.keys()
        self._definitions.update(definitions)
        files = {definition_path.name if definition_path else "ability.yaml": digest}
        self._versions[(source.package, source.version)] = PackageVersion(
            source.package,
            identity.namespace,
            identity.name,
            source.version,
            "component",
            definition_path.parent if definition_path else None,
            "verified",
            definition=definition,
            files=files,
            digest=tree_digest(files),
        )
        return installed or activated

    def versions(self) -> tuple[PackageVersion, ...]:
        """读取受信组件交付的完整能力包供目录呈现。"""
        return tuple(self._versions.values())

    def version(self, package: str, version: str) -> PackageVersion | None:
        """读取精确组件版本，与执行器代次无关。"""
        return self._versions.get((package, version))

    def admit(self, instance: ExecutorInstance) -> bool:
        """由受信生命周期入口接纳当前实例，并撤下被替换的执行器。"""
        if not any(item.principal == instance.principal for item in self._definitions.values()):
            raise CoreError("ACCESS_DENIED", "执行器主体未获发行版核定")
        previous = self._admitted.get(instance.principal)
        if previous is not None and instance.generation <= previous[0].generation:
            if previous == (instance, True):
                return False
            raise CoreError("STALE_REFERENCE", "执行器接纳代次已失效")
        if previous is not None:
            self.withdraw(previous[0])
        self._admitted[instance.principal] = (instance, True)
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
        if self._admitted.get(instance.principal) != (instance, True):
            raise CoreError("ACCESS_DENIED", "执行器实例未获接纳或已撤回")
        if not callable(execute) or not refs or len(set(refs)) != len(refs):
            raise CoreError("INVALID_ARGUMENT", "执行器成员或动作无效")
        for ref in refs:
            item = self._definitions.get(ref)
            if item is None or (item.principal, item.contract) != (instance.principal, contract):
                raise CoreError("ACCESS_DENIED", "执行器与能力定义核定的宿主不匹配")
            if item.approval_kind is not None and not callable(plan):
                raise CoreError("INVALID_ARGUMENT", "需审批的成员缺少计划入口")
        new_refs = set(refs) - self._executors.keys()
        self._executors.update(dict.fromkeys(new_refs, _Executor(instance, execute, plan)))
        return bool(new_refs)

    def withdraw(self, instance: ExecutorInstance) -> bool:
        """撤回精确实例的所有执行器，保留能力声明与已记录的代次。"""
        previous = self._admitted.get(instance.principal)
        if previous is None:
            if not any(item.principal == instance.principal for item in self._definitions.values()):
                return False
        elif instance.generation < previous[0].generation or (
            instance.generation == previous[0].generation and previous != (instance, True)
        ):
            return False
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

    def online(self, ref: ToolRef) -> bool:
        """检查精确成员是否有活动执行器。"""
        return ref in self._executors

    def approval_kind(self, ref: ToolRef) -> str | None:
        """读取 Core 核定的审批类别，不依赖执行器在线状态。"""
        item = self._definitions.get(ref)
        return item.approval_kind if item else None

    async def plan(
        self, ref: ToolRef, address: ManagedCallAddress, arguments: dict[str, JsonValue]
    ) -> dict:
        """请求试算并核对计划回执，保持原逻辑调用地址。"""
        route = self._executors.get(ref)
        if route is None or route.plan is None or self.approval_kind(ref) is None:
            raise CoreError("TOOL_UNAVAILABLE", "组件工具当前没有计划入口")
        try:
            result = await route.plan(ref, address, arguments)
        except TimeoutError as exc:
            raise CoreError("TOOL_TIMEOUT", "组件规划超时") from exc
        self._require_current(ref, route)
        if not isinstance(result, dict):
            raise CoreError("INVALID_TOOL_OUTPUT", "执行器计划必须是 JSON 对象")
        identifier(result.get("plan_id"), "工具计划标识")
        return result

    async def execute(
        self,
        ref: ToolRef,
        address: ManagedCallAddress,
        arguments: dict[str, JsonValue],
        *,
        approval: ApprovedPlan | None,
        authorize: Callable[[], None],
    ) -> JsonValue:
        """把受信调用地址和业务参数分别交给精确实例，核验结果及代次。"""
        route = self._executors.get(ref)
        if route is None:
            raise CoreError("TOOL_UNAVAILABLE", "组件工具当前没有执行器")
        definition = self._definitions[ref]
        if definition.approval_kind is not None and approval is None:
            raise CoreError("APPROVAL_REQUIRED", "组件工具缺少原调用批准")
        payload = json.loads(encode_tool_json(arguments))

        def check_dispatch() -> None:
            self._require_current(ref, route)
            authorize()

        try:
            async with asyncio.timeout(definition.timeout):
                result = await route.execute(ref, address, payload, approval, check_dispatch)
        except Exception as exc:
            if approval is None:
                self._require_current(ref, route)
            if isinstance(exc, CoreError):
                raise
            if isinstance(exc, TimeoutError):
                code = "TOOL_TIMEOUT" if approval is None else "TOOL_EFFECT_UNKNOWN"
                raise CoreError(code, "组件工具执行超时") from exc
            raise CoreError("TOOL_FAILED", "组件工具执行失败") from exc
        if approval is not None and self._executors.get(ref) is not route:
            raise CoreError("TOOL_EFFECT_UNKNOWN", "执行期间组件端口已被撤回或替换")
        self._require_current(ref, route)
        try:
            result = json.loads(encode_tool_json(result))
            if not definition.output.is_valid(result):
                raise CoreError("INVALID_TOOL_OUTPUT", "组件工具结果与登记契约不符")
        except CoreError as exc:
            if approval is not None:
                raise CoreError("TOOL_EFFECT_UNKNOWN", "已批准的工具没有可核验的回执") from exc
            raise
        return result

    def _require_current(self, ref: ToolRef, route: _Executor) -> None:
        if self._executors.get(ref) is not route:
            raise CoreError("TOOL_UNAVAILABLE", "组件工具的执行器已被撤回或替换")
