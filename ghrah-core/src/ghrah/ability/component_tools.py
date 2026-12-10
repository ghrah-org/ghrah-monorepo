"""接纳发行版核定的能力定义，并跟踪受信组件的活动执行器。"""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import yaml
from ghrah.ability.catalog import AbilityCatalog
from ghrah.ability.package.definition import parse_definition
from ghrah.ability.package.sources import capture_packages
from ghrah.ability.records import AbilityPackage, JsonValue, ToolRef, ToolSpec, encode_tool_json
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.errors import CoreError
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry


@dataclass(frozen=True, slots=True)
class ComponentAbility:
    """发行版可信装配给定的包身份、原始摘要、宿主契约及受管只读成员。"""

    package: str
    version: str
    digest: str
    principal: str
    contract: str
    readonly: tuple[str, ...]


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
    [ToolRef, ManagedCallAddress, dict[str, JsonValue]], Awaitable[JsonValue]
]


@dataclass(frozen=True, slots=True)
class _Definition:
    principal: str
    contract: str
    output: Draft202012Validator
    timeout: float


@dataclass(frozen=True, slots=True)
class _Executor:
    instance: ExecutorInstance
    execute: ComponentExecute


class ComponentTools:
    """把已核定的只读定义和短生命周期的执行端口分别接入 Core。"""

    def __init__(self, catalog: AbilityCatalog) -> None:
        self._catalog = catalog
        self._reserved: set[str] | None = None
        self._definitions: dict[ToolRef, _Definition] = {}
        self._admitted: dict[str, tuple[ExecutorInstance, bool]] = {}
        self._executors: dict[ToolRef, _Executor] = {}

    def register_definition(self, source: ComponentAbility, raw: bytes) -> bool:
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
        specs, definitions = [], {}
        for member in source.readonly:
            ref = ToolRef(source.package, source.version, member)
            operation = definition.operations.get(member)
            if (
                operation is None
                or not operation.expose
                or operation.effects
                or operation.mcp is not None
            ):
                raise CoreError("INVALID_ARGUMENT", "受管只读成员缺失或定义不允许只读发布")
            try:
                Draft202012Validator.check_schema(operation.input_schema)
                Draft202012Validator.check_schema(operation.output_schema)
            except SchemaError as exc:
                raise CoreError("INVALID_ARGUMENT", "组件能力成员的输入或结果契约无效") from exc
            specs.append(ToolSpec(member, operation.description, operation.input_schema))
            definitions[ref] = _Definition(
                source.principal,
                source.contract,
                Draft202012Validator(operation.output_schema, registry=Registry()),
                operation.execution.timeout_ms / 1000,
            )
        package = AbilityPackage(source.package, source.version, tuple(specs))
        # Pin 发版确认的原始定义与宿主，目录重开后仍拒绝同版本换内容或换来源。
        binding = json.dumps([digest, source.principal, source.contract, sorted(source.readonly)])
        fingerprint = f"sha256:{hashlib.sha256(binding.encode('utf-8')).hexdigest()}"
        if any(self._catalog.has_member(ref) for ref in definitions) and (
            self._catalog.version_digest(source.package, source.version) != fingerprint
        ):
            raise CoreError("ABILITY_VERSION_CONFLICT", "同版本已有不同的能力来源或定义")
        installed = self._catalog.install(package, digest=fingerprint)
        activated = not definitions.keys() <= self._definitions.keys()
        self._definitions.update(definitions)
        return installed or activated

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

    def register(
        self,
        instance: ExecutorInstance,
        contract: str,
        refs: tuple[ToolRef, ...],
        execute: ComponentExecute,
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
        new_refs = set(refs) - self._executors.keys()
        self._executors.update(dict.fromkeys(new_refs, _Executor(instance, execute)))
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

    async def execute(
        self, ref: ToolRef, address: ManagedCallAddress, arguments: dict[str, JsonValue]
    ) -> JsonValue:
        """把受信调用地址和业务参数分别交给精确实例，核验结果及代次。"""
        route = self._executors.get(ref)
        if route is None:
            raise CoreError("TOOL_UNAVAILABLE", "组件工具当前没有执行器")
        definition = self._definitions[ref]
        payload = json.loads(encode_tool_json(arguments))
        try:
            async with asyncio.timeout(definition.timeout):
                result = await route.execute(ref, address, payload)
        except Exception as exc:
            self._require_current(ref, route)
            if isinstance(exc, CoreError):
                raise
            if isinstance(exc, TimeoutError):
                raise CoreError("TOOL_TIMEOUT", "组件工具执行超时") from exc
            raise CoreError("TOOL_FAILED", "组件工具执行失败") from exc
        self._require_current(ref, route)
        result = json.loads(encode_tool_json(result))
        if not definition.output.is_valid(result):
            raise CoreError("INVALID_TOOL_OUTPUT", "组件工具结果与登记契约不符")
        return result

    def _require_current(self, ref: ToolRef, route: _Executor) -> None:
        if self._executors.get(ref) is not route:
            raise CoreError("TOOL_UNAVAILABLE", "组件工具的执行器已被撤回或替换")
