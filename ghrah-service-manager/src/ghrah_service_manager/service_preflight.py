# SPDX-License-Identifier: Apache-2.0
"""在创建运行域前，以本代服务定义复核实例和模板的派生字段。"""

import re
from graphlib import CycleError, TopologicalSorter

from .manifest import _fields
from .release_files import ReleaseFiles
from .service_contract import (
    LIFECYCLE,
    check_actions,
    check_pointer,
    check_service_artifacts,
    identifier,
    load_service,
    resolve_entry,
    route_actions,
)

type Grants = dict[tuple[str, str, str], dict[str, set[str]]]


def _same(expected: object, actual: object, label: str) -> None:
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            if key not in expected or key not in actual:
                raise ValueError(f"{label}.{key}: 与服务定义字段不一致")
            _same(expected[key], actual[key], f"{label}.{key}")
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        for index, (left, right) in enumerate(zip(expected, actual, strict=True)):
            _same(left, right, f"{label}.{index}")
    elif type(expected) is not type(actual) or expected != actual:
        raise ValueError(f"{label}: 与服务定义不一致")


def _definition(instance: dict, files: ReleaseFiles, label: str, cache: dict) -> dict:
    ref = instance["definition"]
    _fields(ref, {"component", "id", "path"})
    component = identifier(ref["component"])
    artifacts = files.components.get(component)
    path = files.path(ref["path"], artifact=True)
    artifact = files.artifacts[path]
    if (
        not artifacts
        or not any(files.artifact_path(component, key) == ref["path"] for key in artifacts)
        or artifact["kind"] != "assets"
        or artifact.get("format") != "ghrah-service"
        or path.is_symlink()
        or not path.is_file()
    ):
        raise ValueError(f"{label}.definition.path: 需要指定组件的 ghrah-service 文件")
    if path not in cache:
        data = load_service(path)
        check_service_artifacts(data, artifacts, str(path))
        cache[path] = data
    data = cache[path]
    _same(data["id"], ref["id"], f"{label}.definition.id")
    for field, key in (("provider", "provider"), ("kind", "service_kind"), ("schemes", "schemes")):
        _same(data[key], instance[field], f"{label}.{field}")
    for field in ("lifecycle", "restart"):
        if (field in data) != (field in instance):
            raise ValueError(f"{label}.{field}: 策略来源与服务定义不一致")
        _same(data.get(field), instance.get(field), f"{label}.{field}")
    entry = resolve_entry(data)
    entry["path"] = files.artifact_path(component, entry.pop("artifact"))
    _same(entry, instance["entry"], f"{label}.entry")
    config = {
        field: files.artifact_path(component, key) for field, key in data.get("config", {}).items()
    }
    _same(config, instance["configuration"], f"{label}.configuration")
    for field, value in config.items():
        file = files.path(value, artifact=True)
        if file.is_symlink() or not file.is_file():
            raise ValueError(f"{label}.configuration.{field}: 配置引用须为文件")
    return data


def _dependencies(instance: dict, data: dict, services: dict, label: str) -> None:
    declared = data.get("dependencies", {})
    selected = instance["dependencies"]
    if selected.keys() != declared.keys():
        raise ValueError(f"{label}.dependencies: 依赖槽位与服务定义不一致")
    for name, target in selected.items():
        field = f"{label}.dependencies.{name}"
        if target not in services:
            raise ValueError(f"{field}: 依赖须引用普通服务")
        ref = services[target]["definition"]
        for key, value in declared[name].items():
            _same(value, ref["id" if key == "definition" else key], f"{field}.{key}")


def _mount(path: str, declaration: dict) -> str:
    resource = declaration.get("resource", "/")
    return path if resource == "/" else path.rstrip("/") + resource


def _grant(
    grants: Grants, caller: str, target: str, scheme: str, actions: list, field: str
) -> None:
    for action in actions:
        grants.setdefault((caller, target, action), {}).setdefault(scheme, set()).add(field)


def _imports(key: str, instance: dict, definitions: dict, services: dict, grants: Grants) -> None:
    slots = definitions[key].get("imports", {})
    required = {k for k, slot in slots.items() if slot.get("required", True)}
    if not required <= instance["imports"].keys() <= slots.keys():
        raise ValueError(f"imports.{key}: 导入槽位与服务定义不一致")
    derived = {}
    for slot, source in instance["imports"].items():
        field = f"imports.{key}.{slot}"
        _fields(source, {"service", "export", "binding"})
        target = source["service"]
        try:
            binding = services[target]["bindings"][source["binding"]]
            export = definitions[target].get("exports", {})[source["export"]]
        except KeyError as exc:
            raise ValueError(f"{field}: 无效的服务、绑定或导出 {exc}") from exc
        requested = slots[slot]
        scheme = export["scheme"]
        _same(scheme, binding["scheme"], f"{field}.scheme")
        _same(
            requested["contract"],
            definitions[target]["schemes"][scheme]["contract"],
            f"{field}.contract",
        )
        check_actions(requested["actions"], export["actions"], field)
        _grant(grants, key, target, scheme, requested["actions"], field)
        if pointer := requested.get("mount_setting"):
            derived[field] = {
                "source": field,
                "kind": "literal",
                "to": pointer,
                "value": _mount(binding["path"], export),
            }
    seen = set()
    destinations = set()
    for projection in instance["projections"]:
        origin = projection["source"]
        pointer = projection["to"]
        check_pointer(pointer, origin)
        if any(
            pointer == other or pointer.startswith(other + "/") or other.startswith(pointer + "/")
            for other in destinations
        ):
            raise ValueError(f"{origin}: 配置投影目标重叠")
        destinations.add(pointer)
        if origin in seen:
            raise ValueError(f"{key}.projections: 重复来源 {origin}")
        seen.add(origin)
        if origin.startswith(f"projections.{key}."):
            identifier(origin.removeprefix(f"projections.{key}."))
        elif origin in derived:
            _same(derived.pop(origin), projection, origin)
        else:
            raise ValueError(f"{key}.projections: 来源无效 {origin}")
    if derived:
        raise ValueError(f"{key}.projections: 缺少导入投影 {sorted(derived)}")


def _feature(key: str, descriptor: dict, data: dict, bindings: dict) -> dict:
    # 计划未携带特性键，必须能由完整登记描述唯一定位，不能按模块名猜测。
    matches = []
    for feature in data.get("observer", {}).values():
        routes = feature.get("routes", {})
        expected = {
            "component": key,
            "node": feature["node"],
            "module": feature["module"],
            "slots": feature.get("slots", []),
            "routes": [item for _, item in sorted(routes.items())],
        }
        if routes:
            targets = {
                _mount(binding["path"], feature)
                for binding in bindings.values()
                if binding["scheme"] == feature["scheme"]
            }
            if descriptor.get("target") not in targets:
                continue
            expected["target"] = descriptor["target"]
        try:
            _same(expected, descriptor, key)
        except ValueError:
            continue
        matches.append(feature)
    if len(matches) != 1:
        raise ValueError(f"observer_publications.{key}.descriptor: 无法唯一匹配服务发布声明")
    return matches[0]


def _publications(plan: dict, definitions: dict, files: ReleaseFiles, grants: Grants) -> None:
    services = plan["services"]
    entries = plan.get("observer_publications", {})
    graph = {}
    used = set()
    nodes = set()
    routes = set()
    for key, publication in entries.items():
        label = f"integrations.observer.{key}"
        target = publication["target"]
        if key not in services or target not in services:
            raise ValueError(f"{label}: 发布双方须为普通服务")
        asset = files.path(publication["assets"], artifact=True)
        artifact = files.artifacts[asset]
        if artifact["kind"] != "assets" or artifact.get("format") != "web-assets":
            raise ValueError(f"{label}.assets: 需要 web-assets 制品")
        feature = _feature(
            key, publication["descriptor"], definitions[key], services[key]["bindings"]
        )
        node = target, feature["node"]
        if node in nodes:
            raise ValueError(f"{label}: 重复的 Observer 节点")
        nodes.add(node)
        lifecycle = {
            action
            for s in definitions[target]["schemes"].values()
            if s["contract"] == LIFECYCLE
            for action in s["actions"]
        }
        check_actions(["admit", "withdraw"], lifecycle, label)
        binding = services[target]["bindings"][publication["binding"]]
        _grant(grants, key, target, binding["scheme"], ["register"], f"{label}.register_binding")
        for name, route in feature.get("routes", {}).items():
            address = target, route["method"], route["path"]
            if address in routes:
                raise ValueError(f"{label}.routes.{name}: 重复的 Observer 路由")
            routes.add(address)
            _grant(
                grants,
                target,
                key,
                feature["scheme"],
                route_actions(route),
                f"{label}.routes.{name}",
            )
        graph[key] = set()
        if placement := publication.get("placement"):
            parent, slot = placement["parent"], placement["slot"]
            if (parent, slot) in used or slot not in entries[parent]["descriptor"]["slots"]:
                raise ValueError(f"{label}.placement.slot: 重复或未声明的插槽")
            graph[key].add(parent)
            used.add((parent, slot))
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise ValueError("observer_publications: 发布位置成环") from exc


def _access(rules: list, definitions: dict, grants: Grants) -> None:
    # 显式 access.N 属于发行版。导入和登记产生的授权必须完整、精确地还原。
    seen = set()
    owners = {}
    for rule in rules:
        _fields(rule, {"subject", "resource", "actions", "sources"})
        caller, target = rule["subject"], rule["resource"]
        if caller not in definitions or target not in definitions:
            raise ValueError("access: 授权双方须为已选择的服务或模板")
        actions = rule["actions"]
        if (caller, target) in seen or not actions or actions != sorted(set(actions)):
            raise ValueError("access: 授权重复或动作列表无效")
        seen.add((caller, target))
        if rule["sources"].keys() != set(actions):
            raise ValueError("access.sources: 授权与来源不对应")
        for action in actions:
            label = f"access.{caller}.{target}.{action}"
            schemes = grants.pop((caller, target, action), {})
            automatic = {field for values in schemes.values() for field in values}
            fields = rule["sources"][action]
            explicit = {s for s in fields if re.fullmatch(r"access\.(0|[1-9][0-9]*)", s)}
            for source in explicit:
                if owners.setdefault(source, (caller, target)) != (caller, target):
                    raise ValueError(f"{label}.sources: 同一显式授权来源不能跨主体或资源")
            _same(sorted(automatic | explicit), fields, f"{label}.sources")
            affected = {
                k for k, v in definitions[target]["schemes"].items() if action in v["actions"]
            }
            if not affected or (not explicit and affected != schemes.keys()):
                raise ValueError(f"{label}: 缺少授权来源或涉及额外 Scheme")
    if grants:
        raise ValueError(f"access: 缺少派生授权 {sorted(grants)[0]}")


def check_services(plan: dict, files: ReleaseFiles) -> None:
    """检查本代选择的全部定义，包括未开机的普通服务和按需模板。"""
    definitions = {}
    cache = {}
    paths = set()
    identities = {}
    services = plan["services"]
    for group in ("services", "templates"):
        for key, instance in plan[group].items():
            label = f"{group}.{key}"
            try:
                identifier(key)
                data = _definition(instance, files, label, cache)
                ref = instance["definition"]
                identity = (ref["component"], data["id"])
                if identities.setdefault(identity, ref["path"]) != ref["path"]:
                    raise ValueError(f"{label}.definition: 同组件同名定义指向不同文件")
                definitions[key] = data
                _dependencies(instance, data, services, label)
                for name, binding in instance["bindings"].items():
                    field = f"{label}.bindings.{identifier(name)}"
                    _fields(binding, {"scope", "namespace", "scheme", "path"})
                    path = binding["path"]
                    if (
                        group == "templates"
                        or binding["scheme"] not in data["schemes"]
                        or binding["namespace"] != "system"
                        or binding["scope"] != "system"
                        or path in paths
                    ):
                        raise ValueError(f"{field}: 命名绑定重复或与定义不符")
                    paths.add(path)
            except KeyError as exc:
                raise ValueError(f"{label}: 缺少字段或引用 {exc}") from exc
            except ValueError as exc:
                if str(exc).startswith(f"{label}."):
                    raise
                raise ValueError(f"{label}: {exc}") from exc
    grants: Grants = {}
    for key, instance in (services | plan["templates"]).items():
        _imports(key, instance, definitions, services, grants)
    _publications(plan, definitions, files, grants)
    _access(plan["access"], definitions, grants)
