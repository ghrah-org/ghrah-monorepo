# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""将受信组件声明和发行版配置装配成固定启动许可。"""

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from dataclasses import field as dataclass_field
from pathlib import Path

from ghrah_kernel.binding_contract import ServiceBinding
from ghrah_kernel.endpoint import managed_unix_ipc_default, unix_endpoint_factory
from ghrah_kernel.integration.contracts import NAMESPACE_SCHEMES
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import (
    ResolutionScope,
    ResourceNamespace,
    ServiceAccessRule,
    StaticIdentityConfig,
    Subject,
)
from ghrah_kernel.launch import LaunchRecord
from ghrah_kernel.worker import CALLER_IPC_ENV

from . import subject_environment
from .kernel_entry import PythonKernelEntry
from .lifecycle import ACTIONS, LIFECYCLE_CONTRACT, validate_services
from .project_agent import validate_template
from .recovery import StartPolicy
from .service_contract import identifier as _name

_NAMESPACE_SCHEME = NAMESPACE_SCHEMES[0]
_NAMESPACE_ENTRY = "ghrah_kernel.integration.entry"
NAMESPACE_CONTRACT = _NAMESPACE_SCHEME["contract"]
SCOPE = "system"


@dataclass(frozen=True, slots=True)
class Service:
    """受信启动记录及服务装配契约。"""

    launch: LaunchRecord
    dependencies: tuple[str, ...]
    schemes: list[dict]
    bindings: tuple[ServiceBinding, ...]
    definition: tuple[str, str] | None = None
    start_policy: StartPolicy = StartPolicy()
    observer_target: str | None = None
    executor_target: str | None = None

    def lifecycle_scheme(self, action: str) -> str | None:
        """按契约寻找 Init 控制动作，兼容独立生命周期方案。"""
        contracts = ACTIONS.get(action, ())
        matches = [
            spec["name"]
            for spec in self.schemes
            if spec["contract"] in contracts and action in spec["actions"]
        ]
        if len(matches) > 1:
            raise ValueError(f"管理动作重复声明：{action}")
        return matches[0] if matches else None

    def contract(self, scheme: str) -> str:
        """按已经解析的方案取得对应契约。"""
        return next(spec["contract"] for spec in self.schemes if spec["name"] == scheme)

    def has_contract(self, contract: str) -> bool:
        """按声明识别服务角色，不依赖发行版选用的服务名。"""
        return any(spec["contract"] == contract for spec in self.schemes)


@dataclass(frozen=True, slots=True)
class ProjectAgentPolicy:
    """发行版内部的 Project 管理入口、启动模板和状态目录。"""

    subject: str
    template: str
    data_dir: Path


@dataclass(frozen=True, slots=True)
class Distribution:
    """固定启动许可、初始期望状态与静态调用者绑定。"""

    version: str
    initial: tuple[str, ...]
    services: dict[str, Service]
    host: dict
    kernel: PythonKernelEntry = dataclass_field(kw_only=True)
    project_agents: ProjectAgentPolicy | None = None
    names: str | None = None
    policy_dir: Path | None = None


def _identity(key: str) -> Subject:
    return Subject("ghrah", key, "service")


def _fields(
    value: dict, required: set[str], optional: set[str] | frozenset[str] = frozenset()
) -> None:
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ValueError(f"配置字段须包含 {sorted(required)}，可选字段为 {sorted(optional)}")


def _strings(value: list) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(x, str) or not x for x in value):
        raise ValueError("预期非空字符串构成的列表")
    if len(value) != len(set(value)):
        raise ValueError("列表中有重复值")
    return tuple(value)


def _ordered(initial: tuple[str, ...], dependencies: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    order: list[str] = []
    visiting: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise ValueError(f"服务依赖成环：{key}")
        if key not in dependencies:
            raise ValueError(f"未知服务依赖：{key}")
        if key in order:
            return
        visiting.add(key)
        for requirement in dependencies[key]:
            visit(requirement)
        visiting.remove(key)
        order.append(key)

    for key in dependencies:
        visit(key)
    if not set(initial) <= dependencies.keys():
        raise ValueError("初始服务必须已获启动许可")
    enabled = set(initial)
    for key in initial:
        if missing := set(dependencies[key]) - enabled:
            raise ValueError(f"{key} 开机缺少硬依赖：{', '.join(sorted(missing))}")
    return tuple(key for key in order if key in initial)


def _resolve_names(
    providers: dict[str, dict], initial: tuple[str, ...], declared: str | None
) -> str | None:
    if not providers:
        return None
    roots = []
    for key, provider in providers.items():
        schemes = provider["schemes"]
        if (
            provider["provider"] == "namespace"
            or provider["kind"] == "namespace"
            or isinstance(schemes, dict)
            and any(
                isinstance(spec, dict) and spec.get("contract") == NAMESPACE_CONTRACT
                for spec in schemes.values()
            )
        ):
            roots.append(key)
    if len(roots) != 1 or (declared is not None and roots != [declared]):
        raise ValueError("system.names: 非空服务图须有唯一的命名根")
    key = roots[0]
    provider = providers[key]
    if key not in initial or provider.get("requires_ready"):
        raise ValueError(f"system.names: 命名根 {key} 须在开机集合内且没有启动硬依赖")
    if (
        provider["provider"] != "namespace"
        or provider["kind"] != "namespace"
        or provider["launch"] != {"module": _NAMESPACE_ENTRY}
    ):
        raise ValueError(f"system.names: 命名根 {key} 的入口、角色或域种类不符")
    name = _NAMESPACE_SCHEME["name"]
    schemes = provider["schemes"]
    spec = schemes.get(name) if isinstance(schemes, dict) and len(schemes) == 1 else None
    if (
        not isinstance(spec, dict)
        or spec.get("contract") != NAMESPACE_CONTRACT
        or not isinstance(spec.get("actions"), list)
        or any(not isinstance(action, str) for action in spec["actions"])
        or sorted(spec["actions"]) != sorted(_NAMESPACE_SCHEME["actions"])
    ):
        raise ValueError(f"system.names: 命名根 {key} 的 {name} Scheme 或动作与 Kernel 契约不符")
    return key


def _python_caller_modes(raw: dict, providers: dict[str, dict]) -> dict[str, str]:
    services = {key for key, provider in providers.items() if provider["launch"]["module"]}
    default = raw.get("python_caller_ipc_default", managed_unix_ipc_default())
    unix_endpoint_factory(default, setting="python_caller_ipc_default")
    overrides = raw.get("python_caller_ipc", {})
    if not isinstance(overrides, dict) or not overrides.keys() <= services:
        raise ValueError("python_caller_ipc 必须是以已声明 Python module 服务为键的表")
    for service, mode in overrides.items():
        unix_endpoint_factory(mode, setting=f"python_caller_ipc.{service}")
    return {key: overrides.get(key, default) for key in services}


def _assemble_manifest(
    path: Path,
    raw: dict,
    providers: dict[str, dict],
    caller_modes: dict[str, str],
    environment: Mapping[str, str] | None,
    *,
    kernel: PythonKernelEntry,
    names_service: str | None = None,
    policy_dir: Path | None = None,
) -> Distribution:
    version = raw["version"]
    requested = _strings(raw["services"])
    settings = raw.get("settings", {})
    if (
        not isinstance(settings, dict)
        or not settings.keys() <= providers.keys()
        or any(not isinstance(value, dict) for value in settings.values())
    ):
        raise ValueError("设置必须对应已声明服务")
    names = _resolve_names(providers, requested, names_service)
    initial = _ordered(
        requested,
        {key: _strings(value.get("requires_ready", [])) for key, value in providers.items()},
    )
    if names is not None:
        initial = (names, *(key for key in initial if key != names))
    policy = raw.get("project_agents")
    agent_template = None
    if "project_agents" in raw:
        _fields(policy, {"subject", "template"}, {"data_dir"})
        subject, template = _name(policy["subject"]), _name(policy["template"])
        if subject not in initial:
            raise ValueError("Project Agent 管理服务须在初始服务中")
        agent_template = (subject, template)
    launch_env, intent_dir = subject_environment.configure(
        providers,
        settings,
        os.environ if environment is None else environment,
        manifest=path,
        initial=initial,
        policy=policy,
        policy_dir=policy_dir,
    )
    for key, mode in caller_modes.items():
        launch_env[key] = (*launch_env.get(key, ()), (CALLER_IPC_ENV, mode))
    project_agents = None
    if agent_template is not None:
        subject, template = agent_template
        assert intent_dir is not None
        project_agents = ProjectAgentPolicy(subject, template, intent_dir)
    if policy_dir is not None:
        for provider in providers.values():
            if storage := provider.get("instance_storage"):
                storage.setdefault("init_protected", []).append(str(policy_dir))
    principal = _identity("init").ref
    identity = StaticIdentityConfig(
        (_identity("init"), *(_identity(key) for key in providers)),
        (),
        (ResourceNamespace(SCOPE, principal),) if providers else (),
        (ResolutionScope(SCOPE, (SCOPE,), (principal, *(_identity(k).ref for k in providers))),)
        if providers
        else (),
        GrantLifetime("instance"),
        tuple(_access(raw.get("access", []), providers)),
    )
    services = {
        key: _service(
            key, value, settings.get(key, {}), identity, principal, launch_env.get(key, ())
        )
        for key, value in providers.items()
    }
    validate_services(services)
    if project_agents is not None:
        validate_template(project_agents, services, initial)
    paths = [(item.scope, item.path) for service in services.values() for item in service.bindings]
    if len(paths) != len(set(paths)):
        raise ValueError("发行版有重复的命名挂载路径")
    host = {
        "identities": identity.to_dict(),
        "launches": [asdict(service.launch) for service in services.values()],
        "callers": {"control": asdict(identity.bind(principal, SCOPE if providers else None))},
    }
    return Distribution(
        version, initial, services, host, project_agents, names, policy_dir, kernel=kernel
    )


def _access(rules: list, providers: dict[str, dict]):
    if not isinstance(rules, list):
        raise ValueError("授权须使用 access 表数组")
    for index, rule in enumerate(rules):
        _fields(rule, {"subject", "resource", "actions"})
        subject, resource = rule["subject"], rule["resource"]
        if _name(subject) not in providers or _name(resource) not in providers:
            raise ValueError("授权的主体和资源须为已声明服务")
        yield ServiceAccessRule(
            str(index), SCOPE, resource, _strings(rule["actions"]), subject=_identity(subject).ref
        )


def _service(
    key: str,
    raw: dict,
    settings: dict,
    identity: StaticIdentityConfig,
    administrator: str,
    environment: tuple[tuple[str, str], ...],
) -> Service:
    reserved = {
        "service_id",
        "provider",
        "administrator",
        "identities",
        "entry_grants",
        "agent_control",
        "launch_inputs",
    }
    if (
        reserved
        | {"component_config", "instance_storage", "observer_publication", "observer_publications"}
    ) & settings.keys():
        raise ValueError("服务设置不能覆盖装配器持有的身份与入口字段")
    schemes = []
    if not isinstance(raw["schemes"], dict) or not isinstance(raw.get("bindings", {}), dict):
        raise ValueError(f"方案与绑定须使用表：{key}")
    for name, spec in raw["schemes"].items():
        _fields(spec, {"contract", "actions"})
        contract = spec["contract"]
        actions = _strings(spec["actions"])
        if not isinstance(contract, str) or not contract or not actions:
            raise ValueError(f"方案契约或动作为空：{key}/{name}")
        schemes.append({"name": _name(name), "contract": contract, "actions": list(actions)})
    if not schemes:
        raise ValueError(f"服务必须声明至少一个方案：{key}")
    bindings = []
    for item in raw.get("bindings", {}).values():
        _fields(item, {"path", "scheme", "scope", "namespace"})
        if (
            not isinstance(item["path"], str)
            or not item["path"].startswith("/")
            or "//" in item["path"]
            or "\x00" in item["path"]
            or {".", ".."}.intersection(item["path"].split("/"))
            or item["scheme"] not in {spec["name"] for spec in schemes}
            or item["scope"] != SCOPE
            or item["namespace"] != SCOPE
        ):
            raise ValueError(f"无效的命名绑定：{key}")
        bindings.append(ServiceBinding(**{**item, "path": item["path"].rstrip("/") or "/"}))
    configuration = {
        **settings,
        "provider": _name(raw["provider"]),
        "service_id": key,
        "administrator": administrator,
    }
    for field in (
        "component_config",
        "instance_storage",
        "launch_inputs",
        "observer_publication",
        "observer_publications",
    ):
        if field in raw:
            configuration[field] = raw[field]
    if any(
        spec["contract"] == LIFECYCLE_CONTRACT and "publish_ui" in spec["actions"]
        for spec in schemes
    ):
        configuration.setdefault("observer_publication", None)
    direct = raw["launch"]["module"] is None
    if direct:
        principals = {
            rule.subject for rule in identity.access if rule.resource == key and rule.subject
        }
        # Init 仅签发实例有效期。JSON 用 null 表示无独立时间上限。
        configuration["entry_grants"] = {
            principal: {**identity.grant(principal, SCOPE, key), "expiry": None}
            for principal in sorted(principals)
        }
    launch = LaunchRecord(
        key=key,
        kind=_name(raw["kind"]),
        binding=identity.bind(_identity(key).ref, SCOPE),
        configuration=json.dumps(configuration, allow_nan=not direct),
        environment=environment,
        **raw["launch"],
    )
    return Service(
        launch,
        _strings(raw.get("requires_ready", [])),
        schemes,
        tuple(bindings),
        raw.get("definition"),
        raw.get("start_policy", StartPolicy()),
        raw.get("observer_target"),
        settings.get("executor_target"),
    )
