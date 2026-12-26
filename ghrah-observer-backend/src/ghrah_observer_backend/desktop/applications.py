# SPDX-License-Identifier: Apache-2.0
"""将应用声明与发行版许可相交，再绑定本次登记的根发布。"""

from dataclasses import dataclass

from ..catalog import Catalog

HOST_VERSION = 1


@dataclass(frozen=True, slots=True)
class Application:
    """桌面已核准的入口。只有兼容包内的应用可用保留键。"""

    entry: str
    title: str
    capabilities: frozenset[str]


# 旧发行版没有应用清单。显式空清单或选装独立编辑器时不再登记内联副本。
BUNDLED_EDITOR = Application("@editor", "文本编辑器", frozenset({"tabs", "quote", "textFiles"}))


def _names(raw: object) -> frozenset[str]:
    if (
        not isinstance(raw, list)
        or any(not isinstance(name, str) or not name for name in raw)
        or len(raw) != len(set(raw))
    ):
        raise ValueError("桌面能力必须是不重复的名称列表")
    return frozenset(raw)


@dataclass(frozen=True, slots=True)
class Applications:
    """声明不是启动许可。实际发布前没有入口，撤回后也不保留别名。"""

    bundled: tuple[Application, ...] = ()
    declared: tuple[Application, ...] = ()
    incompatible: frozenset[str] = frozenset()

    @property
    def desktop_only(self) -> frozenset[str]:
        """声明了桌面要求的构件不在普通页加载，包括未通过协商的构件。"""
        return self.incompatible | frozenset(a.entry for a in self.declared)

    def resolve(
        self,
        catalog: Catalog,
        native: frozenset[str],
        tabs: frozenset[str],
        lenders: frozenset[str],
        hosts: frozenset[str],
    ) -> tuple[Application, ...]:
        """普通旧构件沿用配置，声明了接口的应用只获得双方都选中的能力。"""
        result = list(self.bundled)
        declarations = {item.entry: item for item in self.declared}
        for node in catalog.nodes:
            if node.parent or node.publication in native:
                continue
            key = node.component
            spec = declarations.get(key)
            if spec:
                result.append(Application(node.publication, spec.title, spec.capabilities))
                continue
            capabilities = set()
            if key in tabs or key in lenders or key in hosts:
                capabilities.add("tabs")
            if key in lenders:
                capabilities.add("offer")
            if key in hosts:
                capabilities.add("quote")
            result.append(Application(node.publication, key.capitalize(), frozenset(capabilities)))
        return tuple(result)


def applications(
    config: dict,
    assets: frozenset[str],
    *,
    tabs: frozenset[str],
    lenders: frozenset[str],
    hosts: frozenset[str],
    files: frozenset[str],
) -> Applications:
    """拒绝畸形配置。缺少必要能力只停用对应应用，不降为普通构件。"""
    if "desktop_applications" not in config:
        return Applications() if "text-editor" in assets else Applications((BUNDLED_EDITOR,))
    raw = config["desktop_applications"]
    if not isinstance(raw, dict) or not raw.keys() <= assets:
        raise ValueError("desktop_applications 必须引用已配置的构件")
    supported = {"tabs": tabs, "offer": lenders, "quote": hosts, "textFiles": files}
    declared = []
    incompatible = set()
    for key, value in raw.items():
        if (
            not isinstance(value, dict)
            or not value.keys() <= {"title", "minimumHost", "required", "optional"}
            or not isinstance(value.get("title"), str)
            or not value["title"].strip()
            or type(value.get("minimumHost")) is not int
            or value["minimumHost"] < 1
        ):
            raise ValueError(f"桌面应用声明无效 {key}")
        required = _names(value.get("required", []))
        optional = _names(value.get("optional", []))
        if required & optional:
            raise ValueError(f"桌面必需与可选能力重复 {key}")
        granted = {name for name in required | optional if key in supported.get(name, ())}
        if "tabs" not in granted:
            granted.difference_update({"offer", "quote"})
        if value["minimumHost"] > HOST_VERSION or not required <= granted:
            incompatible.add(key)
        else:
            declared.append(Application(key, value["title"].strip(), frozenset(granted)))
    return Applications((), tuple(declared), frozenset(incompatible))
