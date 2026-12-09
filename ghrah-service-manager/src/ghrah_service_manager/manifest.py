# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""将受信组件声明和发行版配置装配成固定启动许可。"""

import json
import os
import re
import shutil
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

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
from ghrah_kernel.supervisor import ServiceBinding
from ghrah_kernel.worker import CALLER_IPC_ENV

from . import subject_environment
from .agent_intents import resolve_data_dir as resolve_intent_dir

_NAMESPACE_SCHEME = NAMESPACE_SCHEMES[0]
_NAMESPACE_ENTRY = "ghrah_kernel.integration.entry"
NAMESPACE_CONTRACT = _NAMESPACE_SCHEME["contract"]
LIFECYCLE_CONTRACT = "ghrah.service-lifecycle/v1"
SCOPE = "system"


@dataclass(frozen=True, slots=True)
class Service:
    """受信启动记录及服务装配契约。"""

    launch: LaunchRecord
    dependencies: tuple[str, ...]
    schemes: list[dict]
    bindings: tuple[ServiceBinding, ...]

    def lifecycle_scheme(self, action: str) -> str | None:
        """返回声明了某生命周期动作的方案名。"""
        return next(
            (
                spec["name"]
                for spec in self.schemes
                if spec["contract"] == LIFECYCLE_CONTRACT and action in spec["actions"]
            ),
            None,
        )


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
    project_agents: ProjectAgentPolicy | None = None
    names: str | None = None


def _identity(key: str) -> Subject:
    return Subject("ghrah", key, "service")


def _fields(
    value: dict, required: set[str], optional: set[str] | frozenset[str] = frozenset()
) -> None:
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ValueError(f"配置字段须包含 {sorted(required)}，可选字段为 {sorted(optional)}")


def _name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", value):
        raise ValueError(f"无效标识：{value!r}")
    return value


def _strings(value: list) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(x, str) or not x for x in value):
        raise ValueError("预期非空字符串构成的列表")
    if len(value) != len(set(value)):
        raise ValueError("列表中有重复值")
    return tuple(value)


def _providers(path: Path, components: list) -> dict[str, dict]:
    providers = {}
    component_ids = set()
    for name in _strings(components):
        component_path = path.parent / name
        with component_path.open("rb") as stream:
            component = tomllib.load(stream)
        _fields(component, {"schema", "id", "version", "build"}, {"providers"})
        component_id = _name(component["id"])
        version = component["version"]
        if (
            component_id in component_ids
            or type(component["schema"]) is not int
            or component["schema"] != 1
            or not isinstance(version, str)
            or not version.strip()
            or not isinstance(component["build"], dict)
            or not isinstance(component.get("providers", {}), dict)
        ):
            raise ValueError(f"组件声明无效或重复：{name}")
        component_ids.add(component_id)
        for key, provider in component.get("providers", {}).items():
            if _name(key) in providers or key == "init":
                raise ValueError(f"服务标识重复或保留：{key}")
            _fields(
                provider,
                {"provider", "kind", "schemes"},
                {"module", "exec", "requires_ready", "bindings", "config"},
            )
            directory = component_path.parent
            providers[key] = {**provider, "launch": _launch_entry(provider, directory)}
            if "config" in provider:
                providers[key]["component_config"] = str(
                    _component_file(directory, provider["config"], "config")
                )
    return providers


def _component_file(directory: Path, entry: str, label: str) -> Path:
    if not isinstance(entry, str) or not entry or "\x00" in entry or Path(entry).is_absolute():
        raise ValueError(f"{label} 必须是组件目录内的相对路径")
    resolved = (directory / entry).resolve()
    if not resolved.is_relative_to(directory.resolve()) or not resolved.is_file():
        raise ValueError(f"{label} 必须指向组件目录内的文件")
    return resolved


def _launch_entry(provider: dict, directory: Path) -> dict:
    if ("module" in provider) == ("exec" in provider):
        raise ValueError("服务必须声明 module 或 exec，且只能选择一种")
    if "module" in provider:
        if not isinstance(provider["module"], str):
            raise ValueError("服务 module 必须为字符串")
        return {"module": provider["module"]}

    spec = provider["exec"]
    _fields(spec, {"program"}, {"entry", "args"})
    program = spec["program"]
    if not isinstance(program, str) or not program or "\x00" in program:
        raise ValueError("exec.program 必须为非空程序路径或名称")
    executable = shutil.which(str(directory / program) if "/" in program else program)
    if executable is None:
        raise ValueError(f"找不到可执行程序：{program}")
    arguments = spec.get("args", [])
    if not isinstance(arguments, list) or any(not isinstance(arg, str) for arg in arguments):
        raise ValueError("exec.args 必须是字符串列表")
    if "entry" in spec:
        resolved = _component_file(directory, spec["entry"], "exec.entry")
        arguments = [str(resolved), *arguments]
    return {
        "module": None,
        "executable": str(Path(executable).absolute()),
        "arguments": tuple(arguments),
    }


def _ordered(initial: tuple[str, ...], providers: dict[str, dict]) -> tuple[str, ...]:
    dependencies = {
        key: _strings(value.get("requires_ready", [])) for key, value in providers.items()
    }
    order: list[str] = []
    visiting: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise ValueError(f"服务依赖成环：{key}")
        if key not in providers:
            raise ValueError(f"未知服务依赖：{key}")
        if key in order:
            return
        visiting.add(key)
        for requirement in dependencies[key]:
            visit(requirement)
        visiting.remove(key)
        order.append(key)

    for key in providers:
        visit(key)
    if not set(initial) <= providers.keys():
        raise ValueError("初始服务必须已获启动许可")
    for key in initial:
        if not set(dependencies[key]) <= set(initial):
            raise ValueError(f"初始服务缺少就绪依赖：{key}")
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


def load_manifest(path: Path, *, environment: Mapping[str, str] | None = None) -> Distribution:
    """读取组件及发行版清单，校验依赖并生成内核配置。"""
    with path.open("rb") as stream:
        raw = tomllib.load(stream)
    _fields(
        raw,
        {"schema", "version", "services"},
        {
            "components",
            "settings",
            "access",
            "ready_dependencies",
            "project_agents",
            "python_caller_ipc",
            "python_caller_ipc_default",
        },
    )
    version = raw["version"]
    if type(raw["schema"]) is not int or raw["schema"] != 1:
        raise ValueError("清单 schema 必须是整数 1")
    if not isinstance(version, str) or not version.strip() or "\0" in version:
        raise ValueError("发行版版本必须是非空字符串")
    providers = _providers(path, raw.get("components", []))
    caller_modes = _python_caller_modes(raw, providers)
    additional = raw.get("ready_dependencies", {})
    if not isinstance(additional, dict) or not additional.keys() <= providers.keys():
        raise ValueError("发行版的就绪依赖须对应已声明服务")
    for key, requirements in additional.items():
        if not isinstance(requirements, list):
            raise ValueError("发行版的就绪依赖须为服务列表")
        current = providers[key].get("requires_ready", [])
        providers[key]["requires_ready"] = list(dict.fromkeys((*current, *_strings(requirements))))
    return _assemble_manifest(path, raw, providers, caller_modes, environment)


def _assemble_manifest(
    path: Path,
    raw: dict,
    providers: dict[str, dict],
    caller_modes: dict[str, str],
    environment: Mapping[str, str] | None,
    *,
    names_service: str | None = None,
) -> Distribution:
    version = raw["version"]
    requested = _strings(raw["services"])
    names = _resolve_names(providers, requested, names_service)
    initial = _ordered(requested, providers)
    if names is not None:
        initial = (names, *(key for key in initial if key != names))
    settings = raw.get("settings", {})
    if (
        not isinstance(settings, dict)
        or not settings.keys() <= providers.keys()
        or any(not isinstance(value, dict) for value in settings.values())
    ):
        raise ValueError("设置必须对应已声明服务")
    policy = raw.get("project_agents")
    agent_template = None
    if "project_agents" in raw:
        _fields(policy, {"subject", "template"}, {"data_dir"})
        subject, template = _name(policy["subject"]), _name(policy["template"])
        if subject not in initial:
            raise ValueError("Project Agent 管理服务须在初始服务中")
        agent_template = (subject, template)
    launch_env, subject_databases = subject_environment.configure(
        providers,
        settings,
        os.environ if environment is None else environment,
        manifest=path,
        initial=initial,
        agent_template=agent_template,
    )
    for key, mode in caller_modes.items():
        launch_env[key] = (*launch_env.get(key, ()), (CALLER_IPC_ENV, mode))
    project_agents = None
    if agent_template is not None:
        subject, template = agent_template
        database = subject_databases.get(subject)
        subject_dir = database.parent if database is not None else None
        default_dir = str(subject_dir) if subject_dir else settings.get(subject, {}).get("data_dir")
        intent_dir = resolve_intent_dir(policy.get("data_dir", default_dir), subject_dir)
        project_agents = ProjectAgentPolicy(subject, template, intent_dir)
        if subject_dir is not None:
            subject_environment.record_intents(
                providers[subject], intent_dir, subject_dir, "data_dir" in policy
            )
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
    if project_agents is not None:
        subject, template = project_agents.subject, project_agents.template
        entry = services.get(template)
        if (
            entry is None
            or template in initial
            or entry.bindings
            or entry.lifecycle_scheme("ready") is None
            or any(template in service.dependencies for service in services.values())
        ):
            raise ValueError("Project Agent 启动模板须独立声明、提供 ready 且不含固定命名绑定")
        if services[subject].lifecycle_scheme("check_agent_start") is None:
            raise ValueError("Project Agent 管理服务须提供 check_agent_start")
    paths = [(item.scope, item.path) for service in services.values() for item in service.bindings]
    if len(paths) != len(set(paths)):
        raise ValueError("发行版有重复的命名挂载路径")
    host = {
        "identities": identity.to_dict(),
        "launches": [asdict(service.launch) for service in services.values()],
        "callers": {"control": asdict(identity.bind(principal, SCOPE if providers else None))},
    }
    return Distribution(version, initial, services, host, project_agents, names)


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
    }
    if (reserved | {"component_config", "instance_storage"}) & settings.keys():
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
    for field in ("component_config", "instance_storage"):
        if field in raw:
            configuration[field] = raw[field]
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
    return Service(launch, _strings(raw.get("requires_ready", [])), schemes, tuple(bindings))
