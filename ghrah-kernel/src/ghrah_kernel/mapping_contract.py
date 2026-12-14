# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Shared Mapping 的线协议类型，供内核和 SDK 共同消费。"""

import sys
from dataclasses import dataclass

SHARED_MAPPING = "shared_mapping"
MAPPING_VERSION = 1
MAX_MAPPING_BYTES = 4 * 1024 * 1024
MAX_MAPPING_OFFSET = (1 << 64) - 1

OPERATIONS = {
    "policy_status": ({"admin_cap"}, set()),
    "policy_configure": ({"admin_cap", "mode"}, {"drain_timeout_ms"}),
    "create": ({"handle", "action", "capacity", "mapping_mode"}, {"offset", "deadline", "version"}),
    "next": ({"transfer"}, {"deadline"}),
    "close_transfer": ({"transfer"}, set()),
    "cancel": ({"request_id"}, set()),
    "confirm": ({"reference"}, set()),
    "release": ({"reference"}, set()),
    "query": ({"reference"}, set()),
}


def local_backend() -> str | None:
    """返回此进程能够消费的宿主描述符类型。"""
    return {"linux": "linux-memfd", "win32": "windows-section"}.get(sys.platform)


def offer(role: str) -> dict:
    """构造本 SDK 对指定角色的能力声明。"""
    backend = local_backend()
    return {"role": role, "versions": [MAPPING_VERSION], "backends": [backend] if backend else []}


def validate_offer(value: object, role: str, *, extra: frozenset[str] = frozenset()) -> dict:
    """校验声明结构，保留可与未来版本协商的未知版本和后端。"""
    if (
        not isinstance(value, dict)
        or value.keys() != {"role", "versions", "backends"} | extra
        or value["role"] != role
    ):
        raise ValueError("共享映射能力声明无效")
    versions, backends = value["versions"], value["backends"]
    if (
        not isinstance(versions, list)
        or not versions
        or any(type(version) is not int or version < 1 for version in versions)
        or len(versions) != len(set(versions))
        or not isinstance(backends, list)
        or any(not isinstance(backend, str) or not backend for backend in backends)
        or len(backends) != len(set(backends))
    ):
        raise ValueError("共享映射版本或宿主声明无效")
    return value


def validate_producer(value: object, schemes: list[dict]) -> dict:
    """只允许在已登记方案的动作集合内声明生产能力。"""
    declaration = validate_offer(value, "producer", extra=frozenset({"actions"}))
    declared = declaration["actions"]
    available = {scheme["name"]: set(scheme["actions"]) for scheme in schemes}
    if not isinstance(declared, dict) or not declared or declared.keys() - available.keys():
        raise ValueError("共享映射生产动作不属于登记的方案")
    for scheme, actions in declared.items():
        if (
            not isinstance(actions, list)
            or not actions
            or any(
                not isinstance(action, str) or action not in available[scheme] for action in actions
            )
            or len(set(actions)) != len(actions)
        ):
            raise ValueError("共享映射生产动作超出方案声明")
    return declaration


@dataclass(frozen=True, slots=True)
class MappingWindow:
    """Provider 写入的有效前缀及序列是否结束。"""

    length: int
    eof: bool = True
    version: str | None = None
