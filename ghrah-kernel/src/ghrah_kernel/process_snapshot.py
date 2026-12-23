# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""管理客户端只向监督者交付经过完整校验的进程快照。"""

import base64
from contextlib import suppress
from typing import TYPE_CHECKING
from uuid import uuid4

from .client import RemoteError
from .payloads import decode_payload
from .protocol import ErrorRecord
from .snapshot_contract import MAX_SNAPSHOT_BYTES, SNAPSHOT_PAGES

if TYPE_CHECKING:
    from .kernel_client import KernelClient


def _invalid() -> RemoteError:
    return RemoteError(ErrorRecord("PROTOCOL_ERROR", "监督快照分片或记录不一致"))


def _decode(data: bytearray) -> dict:
    try:
        facts = decode_payload(data)
    except (ValueError, RecursionError) as exc:
        raise _invalid() from exc
    if (
        not isinstance(facts, dict)
        or facts.keys() != {"domains", "policy_requests", "revision"}
        or type(facts["revision"]) is not int
        or facts["revision"] < 0
    ):
        raise _invalid()
    for field, identity in (("domains", "domain_id"), ("policy_requests", "invocation_id")):
        if not isinstance(facts[field], list):
            raise _invalid()
        seen = set()
        for record in facts[field]:
            key = record.get(identity) if isinstance(record, dict) else None
            if not isinstance(key, str) or not key or key in seen:
                raise _invalid()
            seen.add(key)
    return facts


async def _request(client: KernelClient, arguments: dict) -> dict:
    try:
        return await client.call(client.session["proc_handle"], "snapshot", arguments)
    except RemoteError as exc:
        if exc.code != "WAIT_TIMEOUT":
            raise
        # 等待超时不改变视图和位置，原调用即使迟到也不会推进读取。
        return await client.call(client.session["proc_handle"], "snapshot", arguments)


async def _read_view(client: KernelClient, view: str) -> dict:
    data = bytearray()
    total = None
    while True:
        part = await _request(client, {"view": view, "offset": len(data)})
        if (
            not isinstance(part, dict)
            or part.keys() != {"view", "offset", "total", "done", "data"}
            or part["view"] != view
            or type(part["offset"]) is not int
            or part["offset"] != len(data)
            or type(part["total"]) is not int
            or not 0 < part["total"] <= MAX_SNAPSHOT_BYTES
            or (total is not None and total != part["total"])
            or not isinstance(part["data"], str)
        ):
            raise _invalid()
        total = part["total"]
        try:
            block = base64.b64decode(part["data"], validate=True)
        except ValueError as exc:
            raise _invalid() from exc
        if not block or len(data) + len(block) > total:
            raise _invalid()
        data.extend(block)
        if part["done"] is not (len(data) == total):
            raise _invalid()
        if part["done"]:
            return _decode(data)


async def read_snapshot(client: KernelClient) -> dict:
    """兼容单帧内核。视图过期只允许整轮重读一次，任何退出路径都归还视图。"""
    if client.session.get(SNAPSHOT_PAGES) is not True:
        return await _request(client, {})
    for attempt in range(2):
        view = f"{client.session['session_id']}:{uuid4().hex}"
        try:
            return await _read_view(client, view)
        except RemoteError as exc:
            if exc.code != "SNAPSHOT_EXPIRED" or attempt:
                raise
        finally:
            # 连接丢失或已关机时由内核清理，不能覆盖原始错误。
            with suppress(RemoteError, OSError):
                await _request(client, {"release": view})
    raise RuntimeError("快照重试流程不可达")
