# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""确定性轨迹标识。

格式：``{yyyymmdd}-{8位摘要}``，摘要取 ``sha256(session_id|branch_id)`` 前 8 位。
日期取会话首节点的 UTC 日期；缺失时用 ``00000000``，不引入当前时间，保证重跑
得到同一个 id。
"""

from __future__ import annotations

import hashlib

from ghrah.subject.evolution.core.domain.errors import TrajectoryError

__all__ = ["trajectory_id"]


def _date_part(value: str | None) -> str:
    """从 ISO 时间取 UTC 日期；只接受前 10 位 ``YYYY-MM-DD``。"""
    if not value:
        return "00000000"
    candidate = value[:10]
    if len(candidate) != 10 or candidate[4] != "-" or candidate[7] != "-":
        return "00000000"
    digits = candidate.replace("-", "")
    if not digits.isdigit():
        return "00000000"
    return digits


def trajectory_id(session_id: str, branch_id: str, started_at: str | None) -> str:
    """计算一条会话轨迹的确定性标识。

    Args:
        session_id: 会话标识，非空。
        branch_id: 分支标识；无分支时传空串。
        started_at: 会话首节点时间，ISO-8601；缺失时日期段为 ``00000000``。

    Returns:
        ``{yyyymmdd}-{8位摘要}``。

    Raises:
        TrajectoryError: ``session_id`` 为空。
    """
    if not session_id:
        raise TrajectoryError("session_id 不能为空")
    digest = hashlib.sha256(f"{session_id}|{branch_id}".encode()).hexdigest()[:8]
    return f"{_date_part(started_at)}-{digest}"
