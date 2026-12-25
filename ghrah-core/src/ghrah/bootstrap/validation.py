"""校验 TOML 声明、全局 Action 与运行路由表三方一致。"""

import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ghrah.routing.actions import Action
from ghrah.routing.routes import RouteSpec


def core_manifest_path() -> Path:
    """定位随源码或 wheel 发布的 Core 清单。"""
    package = Path(__file__).resolve().parents[1]
    if package.parent.name == "src":
        return package.parent.parent / "core-abilities.toml"
    return package / "core-abilities.toml"


def load_manifest(path: Path | None = None) -> dict[str, Any]:
    """读取 Core 清单并返回 TOML 根映射。"""
    manifest_path = path if path is not None else core_manifest_path()
    with manifest_path.open("rb") as handle:
        return tomllib.load(handle)


def _manifest_schemes(manifest: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
    if (
        manifest.get("kind") != "service"
        or manifest.get("schema") != 2
        or manifest.get("id") != "core-abilities"
        or manifest.get("provider") != "core"
        or manifest.get("service_kind") != "core"
        or manifest.get("entry")
        != {
            "artifact": "wheel",
            "loader": {
                "id": "python-module",
                "schema": 1,
                "options": {"module": "ghrah.project_runtime.core_management"},
            },
        }
    ):
        raise ValueError("Core 服务入口与管理宿主不一致")
    schemes = manifest.get("schemes")
    if not isinstance(schemes, Mapping) or not schemes:
        raise ValueError("Core 服务定义缺少 schemes")
    # 宿主对外发布 publish_ui，内部路由沿用 Action.PUBLISH。
    lifecycle = schemes.get("lifecycle")
    if isinstance(lifecycle, Mapping) and lifecycle.get("actions") == ["publish_ui"]:
        return {**schemes, "lifecycle": {**lifecycle, "actions": [Action.PUBLISH.value]}}
    if isinstance(lifecycle, Mapping) and lifecycle.get("actions") == [Action.PUBLISH.value]:
        raise ValueError("Core 对外生命周期动作须为 publish_ui")
    return schemes


def _runtime_schemes(
    schemes: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
    actions: dict[str, tuple[str, ...]] = {}
    contracts: dict[str, str] = {}
    for spec in schemes:
        name = spec.get("name")
        contract = spec.get("contract")
        declared = spec.get("actions")
        if (
            not isinstance(name, str)
            or not isinstance(contract, str)
            or not isinstance(declared, list)
        ):
            raise ValueError("运行时 Scheme 声明格式无效")
        if name in actions:
            raise ValueError(f"运行时 Scheme 重复声明: {name}")
        if not all(isinstance(action, str) for action in declared):
            raise ValueError(f"运行时 Scheme {name} 的动作必须为字符串")
        actions[name] = tuple(declared)
        contracts[name] = contract
    return actions, contracts


def validate_contract(
    manifest: Mapping[str, Any],
    runtime_schemes: Sequence[Mapping[str, Any]],
    routes: Mapping[Action, RouteSpec],
) -> None:
    """列出所有声明差异并拒绝启动；返回值仅在完全一致时为 None。"""
    declared = _manifest_schemes(manifest)
    runtime_actions, runtime_contracts = _runtime_schemes(runtime_schemes)
    known = {action.value for action in Action}
    issues: list[str] = []
    owners: dict[str, str] = {}

    for scheme_name, spec in declared.items():
        actions = spec.get("actions") if isinstance(spec, Mapping) else None
        if not isinstance(actions, list) or not all(isinstance(item, str) for item in actions):
            issues.append(f"TOML Scheme {scheme_name} 的 actions 必须为字符串列表")
            continue
        for action in actions:
            if action in owners:
                issues.append(f"TOML 重复声明动作 {action}: {owners[action]} 与 {scheme_name}")
            owners[action] = scheme_name
            if action not in known:
                issues.append(f"TOML 声明了 Action 枚举中不存在的动作: {scheme_name}.{action}")
    for scheme_name, actions in runtime_actions.items():
        for action in actions:
            if action not in known:
                issues.append(
                    f"运行时 Scheme {scheme_name} 声明了 Action 枚举中不存在的动作: {action}"
                )

    declared_names = set(declared)
    runtime_names = set(runtime_actions)
    for name in sorted(declared_names - runtime_names):
        issues.append(f"TOML 声明了缺失的运行时 Scheme: {name}")
    for name in sorted(runtime_names - declared_names):
        issues.append(f"运行时多出 TOML 未声明的 Scheme: {name}")
    for name in sorted(declared_names & runtime_names):
        spec = declared[name]
        declared_actions = tuple(spec.get("actions", ())) if isinstance(spec, Mapping) else ()
        if runtime_actions[name] != declared_actions:
            issues.append(
                f"Scheme {name} 动作顺序或集合不一致: "
                f"TOML={list(declared_actions)!r} 运行时={list(runtime_actions[name])!r}"
            )
        declared_contract = spec.get("contract") if isinstance(spec, Mapping) else None
        if runtime_contracts[name] != declared_contract:
            issues.append(
                f"Scheme {name} 契约不一致: TOML={declared_contract!r} "
                f"运行时={runtime_contracts[name]!r}"
            )

    declared_set = set(owners)
    for action in sorted(known - declared_set):
        issues.append(f"Action 枚举中的动作缺少 TOML 声明: {action}")
    route_set = {action.value for action in routes}
    for action in sorted(declared_set - route_set):
        issues.append(f"TOML 声明了缺失路由的动作: {action}")
    for action in sorted(route_set - declared_set):
        issues.append(f"路由表存在 TOML 未声明的动作: {action}")

    if issues:
        raise ValueError("Core 接口声明不一致：\n- " + "\n- ".join(issues))
