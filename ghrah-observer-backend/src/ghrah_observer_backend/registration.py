# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""在接触活动实例前解析固定装配、注册字段与路由约束。"""

import re
from dataclasses import dataclass
from pathlib import Path

from ghrah_kernel.provider import ProviderFault
from ghrah_kernel.rpc_requests import request_capacity
from ghrah_kernel.wire import MAX_MESSAGE_BYTES

DEFAULT_REQUEST_BODY_BYTES = 16 * 1024
# JSON 转义可能把单个字节展开为六个字符，内核消息仍由 wire 独立限制。
MAX_REQUEST_BODY_BYTES = 6 * MAX_MESSAGE_BYTES


@dataclass(frozen=True, slots=True)
class UploadRoute:
    """流式文件路由的写入、提交、取消动作及字节上限。"""

    append: str
    finish: str
    abort: str
    max_bytes: int
    requires_upload_token: bool = False


@dataclass(frozen=True, slots=True)
class Route:
    """一条精确路径绑定到组件公开动作。"""

    method: str
    path: str
    action: str
    upload: UploadRoute | None = None
    timeout_ms: int = 1500
    request_body_bytes: int = DEFAULT_REQUEST_BODY_BYTES

    def action_names(self) -> tuple[str, ...]:
        """返回打开同一 Provider 句柄所需的动作。"""
        if self.upload is None:
            return (self.action,)
        return (self.action, self.upload.append, self.upload.finish, self.upload.abort)


@dataclass(frozen=True, slots=True)
class Placement:
    """发行版为一个构件指定的父构件与插槽。"""

    parent: str
    slot: str


def check_fields(value: dict, required: set[str], optional: frozenset[str] = frozenset()) -> None:
    """拒绝缺失的必填字段和未声明的扩展。"""
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ProviderFault("INVALID_ARGUMENT", "注册字段不完整", effect="NO_EFFECT")


def valid_slot(value: object) -> bool:
    """判断是否是可用的插槽名。"""
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]*", value) is not None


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
            or not valid_slot(item["slot"])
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
    """按路由类型检查请求体、上传限制与动作声明。"""
    check_fields(
        item,
        {"method", "path", "action"},
        frozenset({"upload", "timeout_ms", "request_body_bytes"}),
    )
    timeout_ms = item.get("timeout_ms", 1500)
    request_body_bytes = item.get("request_body_bytes", DEFAULT_REQUEST_BODY_BYTES)
    # 显式声明大正文的管理路由使用 SDK 快照额度，普通路由继续按原声明校验。
    snapshot = request_body_bytes == "rpc"
    if snapshot:
        request_body_bytes = request_capacity()
    if (
        item["method"] not in ("GET", "POST")
        or not isinstance(item["path"], str)
        or not re.fullmatch(r"/api(?:/[a-zA-Z0-9_-]+)+", item["path"])
        or not isinstance(item["action"], str)
        or not item["action"]
        or type(timeout_ms) is not int
        or not 0 < timeout_ms <= 12000
        or type(request_body_bytes) is not int
        or (not snapshot and not 0 < request_body_bytes <= MAX_REQUEST_BODY_BYTES)
        or ("request_body_bytes" in item and (item["method"] != "POST" or "upload" in item))
    ):
        raise ProviderFault("INVALID_ARGUMENT", "路由格式无效", effect="NO_EFFECT")
    upload = None
    if "upload" in item:
        fields = item["upload"]
        check_fields(fields, {"append", "finish", "abort", "max_bytes"}, {"requires_upload_token"})
        names = [item["action"], *(fields[key] for key in ("append", "finish", "abort"))]
        if (
            item["method"] != "POST"
            or not all(isinstance(name, str) and name for name in names)
            or len(set(names)) != 4
            or type(fields.get("requires_upload_token", False)) is not bool
            or type(fields["max_bytes"]) is not int
            or not 0 < fields["max_bytes"] <= 256 << 20
        ):
            raise ProviderFault("INVALID_ARGUMENT", "上传路由描述无效", effect="NO_EFFECT")
        upload = UploadRoute(**fields)
    return Route(
        item["method"], item["path"], item["action"], upload, timeout_ms, request_body_bytes
    )
