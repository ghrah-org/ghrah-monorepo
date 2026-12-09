# SPDX-License-Identifier: Apache-2.0
"""读取已发布的运行描述，复用现有服务和身份装配。"""

import json
import os
import platform
import tomllib
from collections.abc import Mapping
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from .manifest import (
    NAMESPACE_CONTRACT,
    Distribution,
    _assemble_manifest,
    _fields,
    _name,
    _python_caller_modes,
)
from .release_files import ReleaseFiles, release_path

_RESERVED_SETTINGS = {
    "service_id",
    "provider",
    "administrator",
    "identities",
    "entry_grants",
    "agent_control",
    "component_config",
    "instance_storage",
    "observer_publication",
    "observer_publications",
}
_RESERVED_ARGUMENTS = {
    "--provider-fd",
    "--caller-fd",
    "--credential",
    "--enrollment",
    "--config-json",
}


def _merge(defaults: dict, settings: dict) -> dict:
    for key, value in settings.items():
        if isinstance(value, dict) and isinstance(defaults.get(key), dict):
            _merge(defaults[key], value)
        else:
            defaults[key] = value
    return defaults


def _write_projection(settings: dict, pointer: str, value: object) -> None:
    _, slash, suffix = pointer.partition("/")
    if not slash or not pointer.startswith("/"):
        raise ValueError("投影目标须使用 JSON Pointer")
    segments = [segment.replace("~1", "/").replace("~0", "~") for segment in suffix.split("/")]
    if segments[0] in _RESERVED_SETTINGS:
        raise ValueError("投影目标占用系统保留字段")
    target = settings
    for segment in segments[:-1]:
        target = target.setdefault(segment, {})
        if not isinstance(target, dict):
            raise ValueError("配置路径与投影目标重叠")
    if segments[-1] in target:
        raise ValueError("配置路径与投影目标重叠")
    target[segments[-1]] = value


def _projection(item: dict, files: ReleaseFiles, roots: dict[str, Path]) -> object:
    kind = item["kind"]
    base = {"kind", "to", "source"}
    if kind == "release-path":
        _fields(item, base | {"path"})
        return str(files.path(item["path"]))
    if kind == "literal":
        _fields(item, base | {"value"})
        return item["value"]
    if kind == "instance-path":
        _fields(item, base | {"path", "base"})
        root = roots.get(item["base"])
        if root is None:
            raise ValueError(f"{item['source']}: 缺少 {item['base']} 路径基准")
        return str(root if item["path"] == "." else release_path(root, item["path"]).resolve())
    if kind == "instance-setting":
        _fields(item, base | {"key"})
        if item["key"] == "data.root" and "data" in roots:
            return str(roots["data"])
        raise ValueError(f"{item['source']}: 当前实例未提供设置 {item['key']}")
    raise ValueError(f"未知的投影类型：{kind}")


def _settings(key: str, service: dict, files: ReleaseFiles, roots: dict[str, Path]) -> dict:
    config = service["configuration"]
    _fields(config, set(), {"schema_artifact", "defaults_artifact", "file_artifact"})
    _fields(service["settings"], set(), set(service["settings"]))
    settings = {}
    if "defaults_artifact" in config:
        with files.path(config["defaults_artifact"], artifact=True).open("rb") as stream:
            settings = tomllib.load(stream)
    _merge(settings, service["settings"])
    if settings.keys() & _RESERVED_SETTINGS:
        raise ValueError(f"services.{key}.settings: 占用系统保留字段")
    for projection in service["projections"]:
        _write_projection(settings, projection["to"], _projection(projection, files, roots))
    json.dumps(settings, allow_nan=False)
    if "schema_artifact" in config:
        schema_path = files.path(config["schema_artifact"], artifact=True)
        try:
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema, registry=Registry())
            if not validator.is_valid(settings):
                raise ValueError(f"services.{key}.settings: 配置未通过服务 Schema 校验")
        except (SchemaError, Unresolvable) as exc:
            raise ValueError(f"services.{key}.configuration: 无法解析配置 Schema") from exc
    return settings


def _provider(key: str, service: dict, files: ReleaseFiles) -> dict:
    _fields(
        service,
        {
            "definition",
            "provider",
            "kind",
            "entry",
            "schemes",
            "bindings",
            "dependencies",
            "imports",
            "settings",
            "configuration",
            "projections",
        },
        {"python_caller_ipc"},
    )
    definition = service["definition"]
    _fields(definition, {"component", "id", "path"})
    declaration = files.path(definition["path"], artifact=True)
    if not declaration.is_relative_to(files.root / "components" / _name(definition["component"])):
        raise ValueError(f"services.{key}.definition: 定义须来自指定组件")
    if declaration.name != f"{_name(definition['id'])}.toml":
        raise ValueError(f"services.{key}.definition: 定义文件身份不符")
    entry = service["entry"]
    if entry["type"] == "python-module":
        _fields(entry, {"type", "path", "module"})
        files.module(entry["path"], entry["module"])
        launch = {"module": entry["module"]}
    elif entry["type"] == "executable":
        _fields(entry, {"type", "path"}, {"args"})
        executable = files.path(entry["path"], artifact=True)
        args = entry.get("args", [])
        if files.artifacts[executable]["kind"] != "executable" or not os.access(
            executable, os.X_OK
        ):
            raise ValueError(f"services.{key}.entry: 程序不可执行")
        if not isinstance(args, list) or any(
            not isinstance(arg, str) or arg.split("=", 1)[0] in _RESERVED_ARGUMENTS for arg in args
        ):
            raise ValueError(f"services.{key}.entry: 固定参数占用 Kernel 保留字段")
        launch = {"module": None, "executable": str(executable), "arguments": tuple(args)}
    else:
        raise ValueError(f"services.{key}.entry: 当前 Init 不支持此入口类型")
    provider = {
        "provider": service["provider"],
        "kind": service["kind"],
        "schemes": service["schemes"],
        "bindings": service["bindings"],
        "launch": launch,
        "requires_ready": sorted(set(service["dependencies"].values())),
    }
    if config := service["configuration"].get("file_artifact"):
        provider["component_config"] = str(files.path(config, artifact=True))
    return provider


def _check_names(
    names: str | None, services: dict, providers: dict, system: dict, boot: list
) -> None:
    if not providers:
        if names is not None:
            raise ValueError("system.names: 空服务图不可声明命名根")
        return
    if names not in services or names not in boot or providers[names]["requires_ready"]:
        raise ValueError("system.names: 命名根须是开机集合中无依赖的普通服务")
    service = services[names]
    scheme = service["schemes"].get("ns", {})
    if (
        service["provider"] != "namespace"
        or service["kind"] != "namespace"
        or service["entry"]
        != {
            "type": "python-module",
            "path": system["kernel"],
            "module": "ghrah_kernel.integration.entry",
        }
        or scheme.get("contract") != NAMESPACE_CONTRACT
        or {"bind", "unbind", "inspect"} != set(scheme.get("actions", []))
    ):
        raise ValueError("system.names: 命名根入口与受信 Kernel 契约不符")
    for key, provider in providers.items():
        if key != names and (
            provider["kind"] == "namespace"
            or any(
                scheme["contract"] == NAMESPACE_CONTRACT for scheme in provider["schemes"].values()
            )
        ):
            raise ValueError(f"system.names: 额外命名根 {key}")


def load_runtime_plan(
    path: Path,
    *,
    data_root: Path | None = None,
    instance_root: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> Distribution:
    """从经过本代校验的运行描述构造真实 Init 的启动输入。"""
    if path.is_symlink():
        raise ValueError("运行描述须为发布目录内的普通文件")
    try:
        return _load_runtime_plan(path.resolve(), data_root, instance_root, environment)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("runtime-plan.json 字段无效或不完整") from exc


def _load_runtime_plan(
    path: Path,
    data_root: Path | None,
    instance_root: Path | None,
    environment: Mapping[str, str] | None,
) -> Distribution:
    plan = json.loads(path.read_text(encoding="utf-8"))
    _fields(
        plan,
        {
            "kind",
            "schema",
            "id",
            "version",
            "source_commit",
            "target",
            "system",
            "components",
            "wheels",
            "boot",
            "services",
            "templates",
            "access",
        },
        {"project_agents"},
    )
    if plan["kind"] != "runtime-plan" or type(plan["schema"]) is not int or plan["schema"] != 1:
        raise ValueError("需要 runtime-plan Schema 1")
    target = f"{platform.system().lower()}-{platform.machine().lower()}"
    if plan["target"] != target:
        raise ValueError(f"运行描述的目标与当前平台 {target} 不一致")
    system = plan["system"]
    _fields(system, {"init", "kernel", "python"}, {"names", "python_version", "python_caller_ipc"})
    if system["python"] != platform.python_version():
        raise ValueError("运行描述要求不同版本的 Python")
    files = ReleaseFiles(path.parent, plan["components"])
    files.verify_wheels(plan["wheels"])
    for role, module in (("init", "ghrah_init"), ("kernel", "ghrah_kernel")):
        if plan["wheels"].get(f"ghrah-{role}") != system[role]:
            raise ValueError(f"system.{role}: 引导 wheel 未锁定")
        files.module(system[role], module)
    roots = {}
    for key, directory in (("data", data_root), ("instance", instance_root)):
        if directory is not None:
            roots[key] = directory.resolve()
    names = system.get("names")
    services, templates = plan["services"], plan["templates"]
    if services.keys() & templates.keys() or "init" in (services | templates):
        raise ValueError("服务和模板的身份冲突或占用系统标识")
    instances = services | templates
    boot = plan["boot"]
    if not set(boot) <= services.keys():
        raise ValueError("开机集合须引用普通服务")
    providers = {}
    settings = {}
    for key in sorted(instances, key=lambda key: (key != names, key)):
        instance = instances[_name(key)]
        providers[key] = _provider(key, instance, files)
        if not set(providers[key]["requires_ready"]) <= services.keys():
            raise ValueError(f"services.{key}: 依赖须引用普通服务")
        settings[key] = _settings(key, instance, files, roots)
    _check_names(names, services, providers, system, boot)
    access = []
    for rule in plan["access"]:
        _fields(rule, {"subject", "resource", "actions", "sources"})
        target_actions = {
            action
            for spec in providers[rule["resource"]]["schemes"].values()
            for action in spec["actions"]
        }
        if not set(rule["actions"]) <= target_actions:
            raise ValueError("access: 许可包含目标服务未声明的动作")
        access.append({key: rule[key] for key in ("subject", "resource", "actions")})
    raw = {
        "version": plan["version"],
        "services": boot,
        "settings": settings,
        "access": access,
        "python_caller_ipc": {
            key: instance["python_caller_ipc"]
            for key, instance in instances.items()
            if "python_caller_ipc" in instance
        },
    }
    if "python_caller_ipc" in system:
        raw["python_caller_ipc_default"] = system["python_caller_ipc"]
    if "project_agents" in plan:
        if "data" not in roots:
            raise ValueError("project_agents: 需要显式 --data-root")
        policy = dict(plan["project_agents"])
        if set(templates) != {policy["template"]}:
            raise ValueError("project_agents: 模板必须与选型一致")
        policy["data_dir"] = str(release_path(roots["data"], policy.get("data_dir", "init")))
        raw["project_agents"] = policy
    elif templates:
        raise ValueError("templates: 需要 project_agents 策略")
    modes = _python_caller_modes(raw, providers)
    return _assemble_manifest(path, raw, providers, modes, environment, names_service=names)
