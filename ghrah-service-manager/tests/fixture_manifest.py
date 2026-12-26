# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""源码回归夹具的拓扑加载器，仅为测试组装内核输入。"""

import shutil
import tomllib
from collections.abc import Mapping
from pathlib import Path

import ghrah_kernel
from ghrah_service_manager.kernel_entry import PythonKernelEntry
from ghrah_service_manager.manifest import (
    Distribution,
    _assemble_manifest,
    _fields,
    _name,
    _python_caller_modes,
    _strings,
)

# 源码夹具没有安装代。直接记录正在测试的模块，生产读取器仍须核对 wheel。
SOURCE_KERNEL = PythonKernelEntry(Path(ghrah_kernel.__file__).resolve(), "source")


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
    for settings in raw.get("settings", {}).values():
        if not isinstance(settings, dict):
            continue
        for executor in settings.get("executors", {}).values():
            if isinstance(root := executor.get("artifact_root"), str):
                executor["artifact_root"] = str((path.parent / root).resolve())
        if isinstance(root := settings.get("workspace_ability_root"), str):
            settings["workspace_ability_root"] = str((path.parent / root).resolve())
    return _assemble_manifest(path, raw, providers, caller_modes, environment, kernel=SOURCE_KERNEL)
