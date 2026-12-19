# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""kernel.proc.snapshot 的可选分片格式。旧空参数始终请求单帧快照。"""

import base64

from .payloads import encode_payload

SNAPSHOT_PAGES = "process_snapshot_pages_v1"
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024


def page_capacity(view: str, total: int, budget: int) -> int:
    """按最长偏移和结束标志预留 JSON 元数据，再按 Base64 的四字节组换算。"""
    header = {"view": view, "offset": total, "total": total, "done": False, "data": ""}
    return (budget - len(encode_payload(header))) // 4 * 3


def page(view: str, data: bytes, offset: int, capacity: int) -> dict:
    """按原始字节偏移分片，允许一条记录或一个 UTF-8 字符跨页。"""
    block = data[offset : offset + capacity]
    return {
        "view": view,
        "offset": offset,
        "total": len(data),
        "done": offset + len(block) == len(data),
        "data": base64.b64encode(block).decode("ascii"),
    }
