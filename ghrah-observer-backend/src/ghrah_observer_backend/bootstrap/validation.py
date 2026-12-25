# SPDX-License-Identifier: Apache-2.0
"""构建与启动共用的 Observer 声明核验，不依赖工作区或内核 SDK。"""

import tomllib
from pathlib import Path

from ..routing.routes import ROUTES

_CONTRACTS = {"observer": "ghrah.observer.registry/v1", "lifecycle": "ghrah.service-lifecycle/v1"}


def _schemes(data: dict, source: Path) -> list[dict]:
    schemes = data.get("schemes")
    if not isinstance(schemes, dict) or schemes.keys() != _CONTRACTS.keys():
        raise ValueError(f"{source} 的 Observer 方案集合不符")
    if {spec.scheme for spec in ROUTES.values()} != schemes.keys():
        raise ValueError(f"{source} 的动作归属不符")
    result = []
    for name, contract in _CONTRACTS.items():
        spec = schemes[name]
        if not isinstance(spec, dict):
            raise ValueError(f"{source} 的 {name} 声明无效")
        actions = spec.get("actions")
        expected = {r.action.value for r in ROUTES.values() if r.scheme == name}
        if (
            spec.get("contract") != contract
            or not isinstance(actions, list)
            or not all(isinstance(a, str) for a in actions)
            or len(actions) != len(expected)
            or set(actions) != expected
        ):
            raise ValueError(
                f"{source} 的 {name} 契约或动作不符，应为 {contract} {sorted(expected)}"
            )
        result.append({"name": name, "contract": contract, "actions": actions})
    return result


def declarations(component: Path | None = None, service: Path | None = None) -> list[dict]:
    """显式服务定义可独立校验。旧交付继续核对组件清单及对应服务。"""
    if component is None and service is not None:
        return _service_schemes(service)
    if component is None:
        package = Path(__file__).resolve().parents[1]
        if package.parent.name == "src":
            return _service_schemes(
                package.parents[2] / "examples/subject-project-v2/services/observer.toml"
            )
        return _service_schemes(package / "observer.toml")
    data = tomllib.loads(component.read_text())
    provider = data.get("providers", {}).get("observer", {})
    if (
        data.get("id") != "ghrah-observer-backend"
        or provider.get("module") != "ghrah_observer_backend"
        or provider.get("provider") != "observer"
        or provider.get("kind") != "observer"
        or provider.get("bindings")
        != {
            "registration": {
                "scheme": "observer",
                "path": "/observer",
                "scope": "system",
                "namespace": "system",
            }
        }
    ):
        raise ValueError(f"{component} 的 Observer 入口或绑定不符")
    schemes = _schemes(provider, component)
    if service is not None:
        _service_schemes(service)
    return schemes


def _service_schemes(service: Path) -> list[dict]:
    definition = tomllib.loads(service.read_text(encoding="utf-8"))
    if (
        definition.get("kind") != "service"
        or definition.get("schema") != 2
        or definition.get("id") != "observer"
        or definition.get("entry")
        != {
            "artifact": "wheel",
            "loader": {
                "id": "python-module",
                "schema": 1,
                "options": {"module": "ghrah_observer_backend"},
            },
        }
        or definition.get("provider") != "observer"
        or definition.get("service_kind") != "observer"
    ):
        raise ValueError(f"{service} 的 Observer 服务入口不符")
    return _schemes(definition, service)
