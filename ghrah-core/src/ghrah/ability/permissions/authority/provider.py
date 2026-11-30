# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""按 Agent 读取权限策略并按修订复用已解析快照。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ghrah.protocol.permission_control import PermissionPolicy, PermissionPolicyView

__all__ = [
    "PermissionPolicyProvider",
    "PermissionPolicySnapshot",
]


@dataclass(frozen=True)
class PermissionPolicySnapshot:
    """一次读取到的策略快照。

    Attributes:
        policy: 已解析策略；未配置时是 ``standard`` 的等价值。
        revision: 关系库策略修订。
        explicit: 是否存在显式保存的策略行；重置与从未配置均为假。
    """

    policy: PermissionPolicy
    revision: int
    explicit: bool


class PermissionPolicyProvider:
    """按 Agent 读策略，缓存修订与解析结果。

    每次调用都读取当前修订以发现变更；修订不变时复用同一个快照对象，变更时
    重建。一次调用通过 :meth:`pin` 固定当时快照，后续复核不再跟随新修订。

    Args:
        loader: 读取该 Agent 策略视图的异步函数。
    """

    def __init__(self, loader: Callable[[], Awaitable[PermissionPolicyView]]) -> None:
        self._loader = loader
        self._cached: PermissionPolicySnapshot | None = None
        self._lock = asyncio.Lock()

    async def pin(self) -> PermissionPolicySnapshot:
        """固定本次调用使用的策略修订。

        Returns:
            当前修订对应的策略快照。
        """
        async with self._lock:
            view = await self._loader()
            cached = self._cached
            if cached is not None and cached.revision == view.revision:
                return cached
            snapshot = PermissionPolicySnapshot(
                policy=view.policy or PermissionPolicy(),
                revision=view.revision,
                explicit=view.policy is not None,
            )
            self._cached = snapshot
            return snapshot
