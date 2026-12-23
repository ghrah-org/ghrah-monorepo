# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""引导会话自己的监督视图。一次同步编码固定域、待办和修订，逐页等待不持锁。"""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass

from ..payloads import encode_payload
from ..process_reconciliation import EXIT_ACK
from ..rpc_payload import MAX_SEQUENCE
from ..snapshot_contract import MAX_SNAPSHOT_BYTES, SNAPSHOT_PAGES, page, page_capacity
from .builtin_contract import Rejected
from .rpc_payload import result_budget
from .tables import Session

MAX_VIEWS = 8
VIEW_SECONDS = 15


@dataclass(frozen=True, slots=True)
class FrozenSnapshot:
    data: bytes
    capacity: int
    expiry: asyncio.TimerHandle


def _freeze(read: Callable[[bool], dict], session: Session, view: str) -> FrozenSnapshot:
    views = session.snapshot_views
    if len(views) >= MAX_VIEWS:
        raise Rejected("并发监督视图已满", code="QUOTA_EXCEEDED")
    data = encode_payload(read(session.hello.get(EXIT_ACK) is not True))
    if len(data) + sum(len(item.data) for item in views.values()) > MAX_SNAPSHOT_BYTES:
        raise Rejected("会话冻结的监督快照超过字节配额", code="QUOTA_EXCEEDED")
    budget = result_budget(f"invocation:{MAX_SEQUENCE}", session.frame_limit)
    capacity = page_capacity(view, len(data), budget)
    if capacity <= 0:
        raise Rejected("等待回执无法容纳监督分片", code="MESSAGE_TOO_LARGE")
    expiry = asyncio.get_running_loop().call_later(VIEW_SECONDS, views.pop, view, None)
    views[view] = FrozenSnapshot(data, capacity, expiry)
    return views[view]


def snapshot(read: Callable[[bool], dict], session: Session, arguments: dict) -> dict:
    """处理旧请求、幂等分片读取和释放。过期后的续读不能切到新视图。"""
    if arguments == {}:
        return read(session.hello.get(EXIT_ACK) is not True)
    if session.hello.get(SNAPSHOT_PAGES) is not True:
        raise Rejected("未协商监督快照分片", code="NOT_SUPPORTED")
    if arguments.keys() not in ({"view", "offset"}, {"release"}):
        raise Rejected("监督快照请求字段无效")
    view = arguments.get("view", arguments.get("release"))
    if not isinstance(view, str):
        raise Rejected("监督视图标识无效")
    owner, _, token = view.rpartition(":")
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise Rejected("监督视图标识无效")
    if owner != session.session_id:
        raise Rejected("监督视图不属于当前会话", code="ACCESS_DENIED")
    if "release" in arguments:
        if frozen := session.snapshot_views.pop(view, None):
            frozen.expiry.cancel()
        return {}
    offset = arguments["offset"]
    if type(offset) is not int or offset < 0:
        raise Rejected("监督快照偏移无效")
    frozen = session.snapshot_views.get(view)
    if frozen is None:
        if offset:
            raise Rejected("监督视图已过期或已释放", code="SNAPSHOT_EXPIRED")
        frozen = _freeze(read, session, view)
    if offset >= len(frozen.data) or offset % frozen.capacity:
        raise Rejected("监督快照偏移不在分片边界")
    return page(view, frozen.data, offset, frozen.capacity)
