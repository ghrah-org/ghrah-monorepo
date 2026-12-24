# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查的基础枚举与 UTC 时间戳辅助。"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

__all__ = [
    "CheckState",
    "GroupStatus",
    "ItemStatus",
    "Severity",
    "Verdict",
    "utc_now",
]


def utc_now() -> str:
    """当前时刻的 RFC 3339 文本（UTC，秒级精度，``Z`` 结尾）。"""

    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class CheckState(StrEnum):
    """检查任务的状态。

    ``pending`` 是"已创建、等用户点启动"：它没有租约，恢复扫描与 worker 都不会碰它，
    只有显式 ``start`` 才把它推进队列。

    ``invalid`` 不是状态机的一环：它是列表扫描对「崩溃残留目录」的只读投影，
    用来把"少了几个任务"变成可见事实。
    """

    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    STALE = "stale"
    INVALID = "invalid"


class Severity(StrEnum):
    """问题严重级；只决定准入结论，不构成分数。"""

    HIGH = "high"
    WARN = "warn"
    INFO = "info"


class ItemStatus(StrEnum):
    """单个检查项的状态。``skip`` 表示"无法裁决"，不是"通过"。"""

    PASS = "pass"
    FAIL = "fail"
    SKIP = "skip"


class Verdict(StrEnum):
    """二值准入结论（三档，无加权总分）。"""

    PASS = "pass"
    PASS_WITH_WARN = "pass_with_warn"
    REJECT = "reject"


class GroupStatus(StrEnum):
    """检查组是否已实现。"""

    IMPLEMENTED = "implemented"
    RESERVED = "reserved"
