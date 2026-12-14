# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""普通 RPC 的方向协商、正文表示和内联预算，与业务编解码无关。"""

import os
from dataclasses import dataclass

from .mapping_contract import MAPPING_VERSION, local_backend, offer, validate_offer
from .protocol import Envelope, encode_envelope
from .wire import MessageTooLarge

RPC_PAYLOAD = "rpc_payload"
REFERENCE = "rpc_payload_ref"
VERSION = 1
DIRECTIONS = ("request", "result")
MAX_SEQUENCE = (1 << 64) - 1
RESULTS = "rpc_results_v1"
REQUESTS = "rpc_requests_v1"
RESULT_FAULT = "rpc_result_error"


def valid_versioned_ref(ref: dict) -> bool:
    """快照版本由随机标识和完整正文的 SHA-256 摘要构成。"""
    token = ref["reference"]
    return (
        ref["length"] > 0
        and len(token) == 97
        and token[32] == ":"
        and all(c in "0123456789abcdef" for c in token[:32] + token[33:])
    )


def _positive(name: str, default: int) -> int:
    value = int(os.environ.get(name, default))
    if value <= 0:
        raise ValueError(f"{name} 必须为正整数")
    return value


@dataclass(frozen=True, slots=True)
class Limits:
    """各进程独立约束冻结存储和接收工作集，窗口另按共享映射记账。"""

    size: int
    objects: int
    lifetime: float
    progress: float

    @classmethod
    def load(cls) -> Limits:
        """读取本进程的结果资源策略。"""
        return cls(
            _positive("GHRAH_RPC_RESULT_BYTES", 128 << 20),
            _positive("GHRAH_RPC_RESULT_OBJECTS", 64),
            _positive("GHRAH_RPC_RESULT_TTL_MS", 60_000) / 1000,
            _positive("GHRAH_RPC_RESULT_PROGRESS_MS", 10_000) / 1000,
        )


def directions(items: object) -> list[str]:
    """检查非空、无重复的方向列表。"""
    if (
        not isinstance(items, list)
        or not items
        or any(item not in DIRECTIONS for item in items)
        or len(set(items)) != len(items)
    ):
        raise ValueError("普通调用正文方向无效")
    return items


def declaration(role: str, **fields: object) -> dict:
    """声明预算协议。映射读写能力须另行实现并核定。"""
    return {**offer(role), "versions": [VERSION], **fields}


def compatible(value: object, role: str, field: str) -> bool:
    """未知版本和宿主只保留基础 E1。"""
    spec = validate_offer(value, role, extra=frozenset({field}))
    return VERSION in spec["versions"] and local_backend() in spec["backends"]


def provider_actions(value: object, schemes: list[dict]) -> dict:
    """核实每个方向都属于实际登记的动作。"""
    if not compatible(value, "provider", "actions"):
        return {}
    actions = value["actions"]
    available = {item["name"]: set(item["actions"]) for item in schemes}
    if not isinstance(actions, dict) or not actions or actions.keys() - available.keys():
        raise ValueError("正文声明不属于登记的方案")
    for name, declared in actions.items():
        if not isinstance(declared, dict) or not declared or declared.keys() - available[name]:
            raise ValueError("正文声明不属于登记的动作")
        for items in declared.values():
            directions(items)
    return actions


def inline_budget(envelope: Envelope, limit: int) -> int:
    """按空字节串以外的编码长度，求能放下的最大 CBOR 字节串，负一表示无解。"""
    # CBOR null 和零长字节串都占一个字节，长字节串还需要长度前缀。
    if envelope.opaque_payload is not None:
        envelope = envelope.without_payload()
    room = limit - len(encode_envelope(envelope)) + 1
    best = -1
    for head, ceiling in ((1, 23), (2, 255), (3, 65535), (5, 2**32 - 1), (9, MAX_SEQUENCE)):
        best = max(best, min(ceiling, room - head))
        if room <= ceiling + head:
            break
    return best


def accepted_selection(
    selected: object,
    wanted: tuple[str, ...],
    *,
    allow_results: bool = False,
    allow_requests: bool = False,
    reader: dict | None = None,
) -> bool:
    """只保留调用端发起且能够识别的预算协商结果。"""
    if not isinstance(selected, dict) or not wanted:
        return False
    try:
        enabled = directions(selected.get("directions"))
    except ValueError:
        return False
    backend = local_backend()
    if selected.get("mapped_directions") and not (
        isinstance(reader, dict)
        and type(reader.get("version")) is int
        and reader["version"] == MAPPING_VERSION
        and isinstance(reader.get("modes"), list)
        and "window" in reader["modes"]
        and reader.get("role") == "reader"
        and reader.get("backend") == backend
        and reader.get("admission_generation") == selected.get("admission_generation")
    ):
        return False
    return (
        type(selected.get("version")) is int
        and selected["version"] == VERSION
        and backend is not None
        and selected.get("backend") == backend
        and isinstance(selected.get("admission_generation"), str)
        and bool(selected["admission_generation"])
        and set(enabled) <= set(wanted)
        and valid_mapped(
            selected.get("mapped_directions"),
            [
                name
                for name, allowed in (("result", allow_results), ("request", allow_requests))
                if allowed and name in enabled
            ],
        )
    )


def valid_mapped(mapped: object, available: list[str]) -> bool:
    """同时接受旧端的空集合和本次协商方向的无重复子集。"""
    return (
        isinstance(mapped, list)
        and all(item in available for item in mapped)
        and len(set(mapped)) == len(mapped)
    )


def request_limits(selection: dict, receipt: dict) -> dict[str, int]:
    """提取本代句柄可用的请求预算，忽略不兼容的提示。"""
    spec = receipt.get(RPC_PAYLOAD)
    if (
        "request" not in selection["directions"]
        or not isinstance(spec, dict)
        or type(spec.get("version")) is not int
        or spec["version"] != VERSION
        or spec.get("admission_generation") != selection["admission_generation"]
        or not valid_mapped(spec.get("mapped_directions"), selection.get("mapped_directions", []))
        or not isinstance(spec.get("actions"), dict)
    ):
        return {}
    return {
        action: limits["request"]
        for action, limits in spec["actions"].items()
        if isinstance(action, str)
        and isinstance(limits, dict)
        and type(limits.get("request")) is int
        and limits["request"] >= -1
    }


def representation(size: int, first: int, second: int, *, mapped: bool) -> str:
    """超出保守预算且未支持映射时，交给下一跳执行实际编码检查。"""
    if size <= min(first, second):
        return "inline"
    if mapped:
        return "reference"
    return "MESSAGE_TOO_LARGE" if size > first else "check_next"


def encode_inline(message: Envelope, limit: int, downstream: int | None = None) -> bytes:
    """在首次发送前检查本跳和下跳。"""
    # 正文单独就已超限时不再拼出同样巨大的控制帧。
    size = len(message.opaque_payload or b"")
    if size > limit:
        raise MessageTooLarge("消息超过端点上限")
    data = encode_envelope(message)
    if downstream is None:
        if len(data) > limit:
            raise MessageTooLarge("消息超过端点上限")
        return data
    # 本跳已有实际字节数，只需判定本次正文能否放下，无须再次编码元数据。
    first = size if len(data) <= limit else -1
    if representation(size, first, downstream, mapped=False) == "MESSAGE_TOO_LARGE":
        raise MessageTooLarge("消息超过端点上限")
    return data


def reference_error(
    message: Envelope,
    direction: str,
    *,
    allowed: bool = False,
    generation: str | None = None,
) -> str | None:
    """检查引用的线格式及协商前提。通过格式检查不授予领取权。"""
    if REFERENCE not in message.meta:
        return None
    ref = message.meta[REFERENCE]
    if (
        message.opaque_payload is not None
        or message.error is not None
        or not isinstance(ref, dict)
        or ref.keys() != {"version", "direction", "admission_generation", "reference", "length"}
        or type(ref["version"]) is not int
        or ref["direction"] != direction
        or type(ref["length"]) is not int
        or not 0 <= ref["length"] <= MAX_SEQUENCE
        or any(
            not isinstance(ref[k], str) or not ref[k] for k in ("reference", "admission_generation")
        )
    ):
        return "INVALID_ARGUMENT"
    if ref["version"] != VERSION or not allowed:
        return "NOT_SUPPORTED"
    if ref["admission_generation"] != generation:
        return "STALE_REFERENCE"
    return None
