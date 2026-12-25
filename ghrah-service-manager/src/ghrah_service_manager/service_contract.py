# SPDX-License-Identifier: Apache-2.0
"""服务管理器的离线服务契约。下游副本由 export_service_contract.py 生成。"""

import hashlib
import json
import re
import tomllib
from functools import cache
from importlib.resources.abc import Traversable
from pathlib import Path

from jsonschema import Draft202012Validator, validators
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from referencing import Registry, Resource

SCHEMA_VERSION = 2
CONTRACT_FILES = (
    "service_contract.py",
    "schemas/service-v1.json",
    "schemas/service-v2.json",
    "schemas/toml-types-v1.json",
)
LIFECYCLE = "ghrah.service-lifecycle/v1"
RESERVED_ARGS = {
    "--provider-fd",
    "--caller-fd",
    "--credential",
    "--enrollment",
    "--config-json",
    "--windows-bootstrap",
}


class ServiceError(ValueError):
    """服务定义或制品引用无效。"""


def contract_digest(directory: Traversable = Path(__file__).parent) -> str:
    """计算解析器和全部支持版本的联合摘要，统一检出换行符。"""
    digest = hashlib.sha256()
    for name in CONTRACT_FILES:
        digest.update(name.encode() + b"\0")
        digest.update((directory / name).read_text(encoding="utf-8").encode() + b"\0")
    return digest.hexdigest()


@cache
def _types() -> dict:
    return json.loads((Path(__file__).parent / "schemas/toml-types-v1.json").read_bytes())


def identifier(value: str) -> str:
    """按基础类型规则核对实例、组件及制品标识。"""
    if not isinstance(value, str) or not re.fullmatch(_types()["$defs"]["id"]["pattern"], value):
        raise ServiceError(f"无效标识：{value!r}")
    return value


def check_pointer(value: str, label: str) -> None:
    """使用与声明相同的 JSON Pointer 语法检查投影目标。"""
    if not isinstance(value, str) or not re.fullmatch(
        _types()["$defs"]["pointer"]["pattern"], value
    ):
        raise ServiceError(f"{label}: 无效的配置投影目标")


@cache
def _validator(version: int):
    root = Path(__file__).parent / "schemas"
    types = _types()
    registry = Registry().with_resource(types["$id"], Resource.from_contents(types))
    validator = validators.extend(
        Draft202012Validator,
        type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
            "integer", lambda _checker, value: type(value) is int
        ),
    )
    legacy = json.loads((root / "service-v1.json").read_bytes())
    registry = registry.with_resource(legacy["$id"], Resource.from_contents(legacy))
    schema = legacy if version == 1 else json.loads((root / "service-v2.json").read_bytes())
    return validator(schema, registry=registry)


def validate_schema(data: dict, path: Path) -> None:
    """仅检查服务文档的结构，不解析运行入口或执行服务。"""
    if data.get("kind") != "service":
        raise ServiceError(f"{path}:kind: 需要 'service'，实际为 {data.get('kind')!r}")
    actual = data.get("schema")
    if type(actual) is not int or actual not in (1, SCHEMA_VERSION):
        raise ServiceError(f"{path}:schema: 需要整数 1 或 {SCHEMA_VERSION}，实际为 {actual!r}")
    errors = sorted(_validator(actual).iter_errors(data), key=lambda e: str(e.path))
    if errors:
        error = errors[0]
        field = ".".join(map(str, error.absolute_path)) or "<root>"
        raise ServiceError(f"{path}:{field}: {error.message}")


def _reference(mapping: dict, key: str, label: str) -> dict:
    if key not in mapping:
        raise ServiceError(f"{label}: 未定义引用 {key!r}")
    return mapping[key]


def check_specifier(value: str, label: str) -> None:
    """核对工具版本约束的语法。"""
    try:
        SpecifierSet(value)
    except InvalidSpecifier as exc:
        raise ServiceError(f"{label}: {exc}") from exc


def resolve_entry(service: dict) -> dict:
    """将经过校验的加载器选项编译成启动计划使用的入口，保留原始声明。"""
    entry = service["entry"]
    if service["schema"] == 1:
        return dict(entry)
    loader = entry["loader"]
    options = dict(loader.get("options", {}))
    if loader["id"] == "node-script" and "version" in options:
        options["node_version"] = options.pop("version")
    return {"artifact": entry["artifact"], "type": loader["id"], **options}


def load_service(path: Path) -> dict:
    """读取服务声明，检查文件身份、动作声明与本地引用。"""
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ValueError("文件超过 1048576 字节")
        raw = path.read_bytes()
    except (OSError, ValueError) as exc:
        raise ServiceError(f"{path}: {exc}") from exc
    return parse_service(raw, path)


def parse_service(raw: bytes, path: Path) -> dict:
    """直接检查已取得的声明字节，路径仅用于身份核对和诊断。"""
    if len(raw) > 1024 * 1024:
        raise ServiceError(f"{path}: 文件超过 1048576 字节")
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise ServiceError(f"{path}: {exc}") from exc
    validate_schema(data, path)
    if path.name != f"{data['id']}.toml":
        raise ServiceError(f"{path}:id: 服务定义 ID 必须与文件名一致")
    entry = resolve_entry(data)
    field = "entry.loader.options" if data["schema"] == 2 else "entry"
    for index, argument in enumerate(entry.get("args", [])):
        if argument.split("=", 1)[0] in RESERVED_ARGS:
            raise ServiceError(f"{path}:{field}.args.{index}: 受管入口参数由 Kernel 注入")
    if "node_version" in entry:
        version_key = "version" if data["schema"] == 2 else "node_version"
        check_specifier(entry["node_version"], f"{path}:{field}.{version_key}")

    schemes = data["schemes"]
    lifecycle = set()
    for name, scheme in schemes.items():
        if scheme["contract"] == LIFECYCLE:
            duplicates = lifecycle.intersection(scheme["actions"])
            if duplicates:
                actions = ", ".join(sorted(duplicates))
                raise ServiceError(f"{path}:schemes.{name}.actions: 生命周期动作重复 {actions}")
            lifecycle.update(scheme["actions"])
    for name, export in data.get("exports", {}).items():
        label = f"{path}:exports.{name}"
        scheme = _reference(schemes, export["scheme"], f"{label}.scheme")
        check_actions(export["actions"], scheme["actions"], f"{label}.actions")
    for name, feature in data.get("observer", {}).items():
        label = f"{path}:observer.{name}"
        if "publish_ui" not in lifecycle:
            raise ServiceError(f"{label}: 缺少生命周期动作 publish_ui")
        routes = feature.get("routes", {})
        if routes:
            scheme = _reference(schemes, feature["scheme"], f"{label}.scheme")
            for route_name, route in routes.items():
                actions = route_actions(route)
                route_label = f"{label}.routes.{route_name}"
                if len(actions) != len(set(actions)):
                    raise ServiceError(f"{route_label}: 上传动作须互异")
                check_actions(actions, scheme["actions"], route_label)
    return data


def route_actions(route: dict) -> list[str]:
    """枚举 Observer 路由所需的动作，包括上传步骤。"""
    actions = [route["action"]]
    if upload := route.get("upload"):
        actions.extend(upload[key] for key in ("append", "finish", "abort"))
    return actions


def check_actions(requested: list[str], available: list[str] | set[str], label: str) -> None:
    """拒绝未在目标契约中声明的动作。"""
    missing = set(requested).difference(available)
    if missing:
        raise ServiceError(f"{label}: 未获声明的动作 {', '.join(sorted(missing))}")


def check_service_artifacts(service: dict, artifacts: dict, label: str) -> None:
    """核对入口与配置引用所需的本组件制品格式。"""
    entry = resolve_entry(service)
    kind, format_name = {
        "python-module": ("package", "wheel"),
        "node-script": ("assets", "node-script"),
        "executable": ("executable", None),
    }[entry["type"]]
    check_artifact(artifacts, entry["artifact"], kind, format_name, f"{label}:entry.artifact")
    for key, format_name in (
        ("defaults_artifact", "toml-defaults"),
        ("schema_artifact", "json-schema"),
        ("file_artifact", "config-file"),
    ):
        if reference := service.get("config", {}).get(key):
            check_artifact(artifacts, reference, "assets", format_name, f"{label}:config.{key}")


def check_artifact(
    artifacts: dict, key: str, kind: str, format_name: str | None, label: str
) -> dict:
    """解析制品并核对消费入口要求的类型。"""
    artifact = _reference(artifacts, key, label)
    if artifact["kind"] != kind or (format_name and artifact.get("format") != format_name):
        expected = f"{kind}/{format_name}" if format_name else kind
        raise ServiceError(f"{label}: 制品 {key!r} 必须为 {expected}")
    return artifact
