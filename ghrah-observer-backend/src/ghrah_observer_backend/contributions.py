# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""校验并投影构件向宿主声明的通用 UI 扩展贡献。"""

import re
from dataclasses import dataclass

from ghrah_kernel.provider import ProviderFault

MAX_CONTRIBUTIONS = 64
_DOTTED_NAME = re.compile(r"[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+")
_SLUG = re.compile(r"[a-z][a-z0-9-]{0,63}")
_EXPORT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]{0,127}")


@dataclass(frozen=True, slots=True)
class Contribution:
    """模块导出的一个具名 UI 贡献点，由 Observer 原样交给通用宿主。"""

    point: str
    id: str
    label: str
    order: int
    icon: str
    view: str

    @property
    def identity(self) -> tuple[str, str]:
        """返回跨构件唯一的贡献身份。"""
        return self.point, self.id


def _invalid() -> ProviderFault:
    return ProviderFault("INVALID_ARGUMENT", "扩展贡献描述无效", effect="NO_EFFECT")


def parse_contributions(raw: object) -> tuple[Contribution, ...]:
    """把发布包中的贡献列表解析为不可变描述，拒绝未知字段和重复身份。"""
    if not isinstance(raw, list) or len(raw) > MAX_CONTRIBUTIONS:
        raise _invalid()
    parsed: list[Contribution] = []
    identities: set[tuple[str, str]] = set()
    for item in raw:
        if (
            not isinstance(item, dict)
            or not {"point", "id", "label", "icon", "view"} <= item.keys()
            or not item.keys() <= {"point", "id", "label", "order", "icon", "view"}
        ):
            raise _invalid()
        point, identifier, label = item["point"], item["id"], item["label"]
        order = item.get("order", 100)
        icon, view = item["icon"], item["view"]
        if (
            not isinstance(point, str)
            or len(point) > 80
            or not _DOTTED_NAME.fullmatch(point)
            or not isinstance(identifier, str)
            or not _SLUG.fullmatch(identifier)
            or not isinstance(label, str)
            or not label.strip()
            or len(label.strip()) > 64
            or type(order) is not int
            or not -10000 <= order <= 10000
            or not isinstance(icon, str)
            or not _EXPORT.fullmatch(icon)
            or not isinstance(view, str)
            or not _EXPORT.fullmatch(view)
        ):
            raise _invalid()
        contribution = Contribution(point, identifier, label.strip(), order, icon, view)
        if contribution.identity in identities:
            raise ProviderFault("CONFLICT", "注册包内扩展贡献重复", effect="NO_EFFECT")
        identities.add(contribution.identity)
        parsed.append(contribution)
    return tuple(parsed)


def contribution_entries(
    contributions: tuple[Contribution, ...],
    *,
    owner: str,
    module: str,
) -> list[dict]:
    """把一份发布中的贡献投影为目录条目，按顺序和身份稳定排列。"""
    ordered = sorted(contributions, key=lambda item: (item.order, item.point, item.id))
    return [
        {
            "point": item.point,
            "id": item.id,
            "label": item.label,
            "order": item.order,
            "icon": item.icon,
            "view": item.view,
            "owner": owner,
            "module": module,
        }
        for item in ordered
    ]
