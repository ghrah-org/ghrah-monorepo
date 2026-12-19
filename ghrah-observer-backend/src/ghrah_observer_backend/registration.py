# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""在接触活动实例前解析固定装配、注册字段与路由约束。"""

from pathlib import Path

from ghrah_kernel.provider import ProviderFault
from ghrah_kernel.rpc_requests import request_capacity
from ghrah_kernel.wire import MAX_MESSAGE_BYTES

from .entity.context import RegistryError
from .entity.publication import DEFAULT_REQUEST_BODY_BYTES as DEFAULT_REQUEST_BODY_BYTES
from .entity.publication import Placement, Route
from .routing import decode
from .service.projection import resolve_route

MAX_REQUEST_BODY_BYTES = 6 * MAX_MESSAGE_BYTES


def parse_placements(raw: dict, assets: dict[str, Path]) -> dict[str, Placement]:
    """检查固定挂载关系，拒绝环和槽位冲突。"""
    if not isinstance(raw, dict) or not raw.keys() <= assets.keys():
        raise ValueError("NodeTree 位置须引用已配置构件")
    placements = {}
    for component, item in raw.items():
        if (
            not isinstance(item, dict)
            or item.keys() != {"parent", "slot"}
            or not isinstance(item["parent"], str)
            or item["parent"] not in assets
            or not decode.valid_slot(item["slot"])
        ):
            raise ValueError("NodeTree 父构件或插槽无效")
        placements[component] = Placement(**item)
    if len(set(placements.values())) != len(placements):
        raise ValueError("同一父构件插槽只能挂载一个子构件")
    for component in placements:
        visited = set()
        while component in placements:
            if component in visited:
                raise ValueError("NodeTree 父子关系成环")
            visited.add(component)
            component = placements[component].parent
    return placements


def parse_route(item: dict) -> Route:
    """兼容清单工具对单条路由的独立校验。"""
    try:
        return resolve_route(decode.route(item, MAX_REQUEST_BODY_BYTES), request_capacity())
    except RegistryError as exc:
        raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc


def check_fields(value: dict, required: set[str], optional: frozenset[str] = frozenset()) -> None:
    """拒绝缺失的必填字段和未声明的扩展。"""
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ProviderFault("INVALID_ARGUMENT", "注册字段不完整", effect="NO_EFFECT")


valid_slot = decode.valid_slot
