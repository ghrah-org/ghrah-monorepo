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

from .kernel_entry import NativeKernelEntry, PythonKernelEntry
from .manifest import (
    Distribution,
    _assemble_manifest,
    _fields,
    _name,
    _python_caller_modes,
)
from .native_kernel import NativePlanError
from .observer_plan import install_publications
from .recovery import StartPolicy
from .release_files import ReleaseFiles, release_path
from .service_contract import RESERVED_ARGS
from .service_preflight import check_services
from .subject_environment import declaration

_RESERVED_SETTINGS = {
    "service_id",
    "provider",
    "administrator",
    "identities",
    "entry_grants",
    "agent_control",
    "component_config",
    "instance_storage",
    "launch_inputs",
    "observer_publication",
    "observer_publications",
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


def _settings(
    key: str, service: dict, provider: dict, files: ReleaseFiles, roots: dict[str, Path]
) -> dict:
    config = service["configuration"]
    _fields(config, set(), {"schema_artifact", "defaults_artifact", "file_artifact"})
    _fields(service["settings"], set(), set(service["settings"]))
    settings = {}
    if "defaults_artifact" in config:
        with files.path(config["defaults_artifact"], artifact=True).open("rb") as stream:
            settings = tomllib.load(stream)
    if "launch_inputs" in settings:
        provider["launch_keys"] = declaration(provider, settings.pop("launch_inputs"))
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
        {"python_caller_ipc", "lifecycle", "restart"},
    )
    definition = service["definition"]
    _fields(definition, {"component", "id", "path"})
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
            not isinstance(arg, str) or arg.split("=", 1)[0] in RESERVED_ARGS for arg in args
        ):
            raise ValueError(f"services.{key}.entry: 固定参数占用 Kernel 保留字段")
        launch = {"module": None, "executable": str(executable), "arguments": tuple(args)}
    else:
        raise ValueError(f"services.{key}.entry: 当前 Init 不支持此入口类型")
    provider = {
        "definition": (definition["component"], definition["id"]),
        "provider": service["provider"],
        "start_policy": StartPolicy.from_plan(
            service.get("lifecycle", {}), service.get("restart", {"policy": "never"})
        ),
        "kind": service["kind"],
        "schemes": service["schemes"],
        "bindings": service["bindings"],
        "launch": launch,
        "requires_ready": sorted(set(service["dependencies"].values())),
    }
    if config := service["configuration"].get("file_artifact"):
        provider["component_config"] = str(files.path(config, artifact=True))
    return provider


def _check_names(names: str | None, services: dict, providers: dict, sdk: str) -> None:
    if not providers:
        if names is not None:
            raise ValueError("system.names: 空服务图不可声明命名根")
        return
    if (
        not isinstance(names, str)
        or names not in services
        or services[names]["entry"]["path"] != sdk
    ):
        raise ValueError("system.names: 命名根须是入口来自同代 Kernel 制品的普通服务")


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
    path = path.resolve()
    plan = json.loads(path.read_text(encoding="utf-8"))
    error = NativePlanError if isinstance(plan, dict) and plan.get("schema") == 4 else ValueError
    try:
        return _load_runtime_plan(plan, path, data_root, instance_root, environment)
    except (KeyError, TypeError, AttributeError) as exc:
        raise error("runtime-plan.json 字段无效或不完整") from exc
    except (OSError, ValueError) as exc:
        if error is NativePlanError:
            raise NativePlanError(str(exc)) from exc
        raise


def _load_runtime_plan(
    plan: dict,
    path: Path,
    data_root: Path | None,
    instance_root: Path | None,
    environment: Mapping[str, str] | None,
) -> Distribution:
    if (
        plan["kind"] != "runtime-plan"
        or type(plan["schema"]) is not int
        or plan["schema"] not in (2, 3, 4)
    ):
        raise ValueError("需要正式的 runtime-plan Schema 2、3 或 4，请重新构建发行版")
    packaged = plan["schema"] in (3, 4)
    native = plan["schema"] == 4
    base = "packages" if packaged else "components"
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
            base,
            *({"assembly"} if packaged else set()),
            "wheels",
            "boot",
            "services",
            "templates",
            "access",
        },
        {"project_agents", "observer_publications"},
    )
    target = f"{platform.system().lower()}-{platform.machine().lower()}"
    if plan["target"] != target:
        raise ValueError(f"运行描述的目标与当前平台 {target} 不一致")
    system = plan["system"]
    _fields(
        system,
        {"manager", "kernel", "python"},
        {"names", "python_version", "python_caller_ipc", "startup_timeout_ms"},
    )
    if "startup_timeout_ms" in system and (
        type(system["startup_timeout_ms"]) is not int or system["startup_timeout_ms"] <= 0
    ):
        raise ValueError("system.startup_timeout_ms 须为正整数")
    if system["python"] != platform.python_version():
        raise ValueError("运行描述要求不同版本的 Python")
    wheels = plan["wheels"]
    manager = system["manager"]
    if (
        wheels.get("ghrah-service-manager") != manager
        or "ghrah-init" in wheels
        or not manager.startswith(f"{base}/ghrah-service-manager/")
    ):
        raise ValueError("system.manager: 引导 wheel 须唯一锁定到 ghrah-service-manager")
    sdk = wheels.get("ghrah-kernel")
    if not sdk or (not native and sdk != system["kernel"]):
        raise ValueError("system.kernel: 引导 wheel 未锁定")
    files = (
        ReleaseFiles.from_packages(path.parent, plan)
        if packaged
        else ReleaseFiles(path.parent, plan["components"])
    )
    files.verify_wheels(wheels)
    files.module(system["manager"], "ghrah_service_manager")
    kernel_path = files.path(system["kernel"], artifact=True)
    if native:
        from .package_runtime import NATIVE_PIN, NATIVE_SHA256, SDK_MODULES

        for module in SDK_MODULES:
            files.module(sdk, module)
        kernel = NativeKernelEntry(kernel_path, NATIVE_PIN["version"], NATIVE_SHA256, plan["id"])
    else:
        kernel = PythonKernelEntry(kernel_path, files.artifacts[kernel_path]["version"])
        files.module(sdk, kernel.module)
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
    check_services(plan, files)
    providers = {}
    settings = {}
    for key in sorted(instances, key=lambda key: (key != names, key)):
        instance = instances[_name(key)]
        providers[key] = _provider(key, instance, files)
        if not set(providers[key]["requires_ready"]) <= services.keys():
            raise ValueError(f"services.{key}: 依赖须引用普通服务")
        settings[key] = _settings(key, instance, providers[key], files, roots)
        if packaged and instance["kind"] == "observer":
            settings[key]["service_declaration"] = str(
                files.path(instance["definition"]["path"], artifact=True)
            )
    _check_names(names, services, providers, sdk)
    if any(providers[key]["start_policy"].max_attempts for key in templates):
        raise ValueError("Project Agent 模板使用独立的恢复策略")
    if names is not None and providers[names]["start_policy"].max_attempts:
        raise ValueError("命名根随整实例恢复")
    publications = plan.get("observer_publications", {})
    if not isinstance(publications, dict) or not publications.keys() <= services.keys():
        raise ValueError("observer_publications 只接受普通服务登记")
    install_publications(publications, providers, settings, files)
    access = [
        {key: rule[key] for key in ("subject", "resource", "actions")} for rule in plan["access"]
    ]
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
    policy_dir = roots["data"] / "init" if "data" in roots else None
    return _assemble_manifest(
        path,
        raw,
        providers,
        modes,
        environment,
        kernel=kernel,
        names_service=names,
        policy_dir=policy_dir,
    )
