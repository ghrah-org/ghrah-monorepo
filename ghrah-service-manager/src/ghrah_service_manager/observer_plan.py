# SPDX-License-Identifier: Apache-2.0
"""预检发行版核定的 Observer 登记，生成两端启动配置。"""

import re

from .manifest import LIFECYCLE_CONTRACT, _fields
from .release_files import ReleaseFiles

REGISTRY = "ghrah.observer.registry/v1"


def _depends_on(publisher: str, target: str, providers: dict) -> bool:
    remaining = list(providers[publisher]["requires_ready"])
    visited = set()
    while remaining:
        dependency = remaining.pop()
        if dependency == target:
            return True
        if dependency not in visited:
            visited.add(dependency)
            remaining.extend(providers[dependency]["requires_ready"])
    return False


def _lifecycle(provider: dict) -> set[str]:
    return {
        action
        for scheme in provider["schemes"].values()
        if scheme["contract"] == LIFECYCLE_CONTRACT
        for action in scheme["actions"]
    }


def install_publications(
    entries: dict, providers: dict, settings: dict, files: ReleaseFiles
) -> None:
    """把核定登记描述从运行描述投影至已选择且隔离的两端。"""
    for publisher, entry in entries.items():
        _fields(entry, {"target", "binding", "assets", "descriptor"}, {"placement"})
        target = entry["target"]
        if publisher == target or _depends_on(publisher, target, providers):
            raise ValueError(f"Observer 登记者不能硬依赖网关：{publisher}")
        source, observer = providers[publisher], providers[target]
        if "publish_ui" not in _lifecycle(source) or not {"admit", "withdraw"} <= _lifecycle(
            observer
        ):
            raise ValueError(f"Observer 发布者和目标缺少登记生命周期动作：{publisher}")
        binding = observer["bindings"][entry["binding"]]
        scheme = observer["schemes"][binding["scheme"]]
        if scheme["contract"] != REGISTRY or "register" not in scheme["actions"]:
            raise ValueError(f"Observer 登记绑定无效：{publisher}")
        descriptor = entry["descriptor"]
        _fields(descriptor, {"component", "node", "module", "routes", "slots"}, {"target"})
        routes = descriptor["routes"]
        if not isinstance(routes, list) or not all(isinstance(route, dict) for route in routes):
            raise ValueError(f"Observer 路由须为对象列表：{publisher}")
        if any("upload" in route and "timeout_ms" in route for route in routes):
            raise ValueError(f"Observer 上传分阶段计时，不能声明 timeout_ms：{publisher}")
        module = descriptor["module"]
        if descriptor["component"] != publisher or not re.fullmatch(r"[a-zA-Z0-9_-]+\.js", module):
            raise ValueError(f"Observer 登记描述身份或模块名无效：{publisher}")
        assets = files.path(entry["assets"], artifact=True)
        if not assets.is_dir() or not files.path(f"{entry['assets']}/{module}").is_file():
            raise ValueError(f"Observer 登记资产无效：{publisher}")
        source["observer_target"] = target
        source["observer_publication"] = {
            "target": target,
            "path": binding["path"],
            "descriptor": descriptor,
        }
        observer.setdefault("observer_publications", {})[publisher] = descriptor
        roots = settings[target].setdefault("asset_roots", {})
        placements = settings[target].setdefault("placements", {})
        if publisher in roots or publisher in placements:
            raise ValueError(f"Observer 核定登记与手工资产或插槽设置重叠：{publisher}")
        roots[publisher] = str(assets)
        if placement := entry.get("placement"):
            _fields(placement, {"parent", "slot"})
            if entries[placement["parent"]]["target"] != target:
                raise ValueError(f"Observer 父子节点须登记到同一网关：{publisher}")
            placements[publisher] = placement
