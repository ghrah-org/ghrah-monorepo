# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""记录映射在途额度和 SDK 归还，实体页由宿主管理。"""

import asyncio
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass

from ..mapping import MAX_MAPPING_BYTES
from .tables import KernelFault


def _limit(name: str, default: int | None) -> int | None:
    value = int(os.environ[name]) if name in os.environ else default
    if value is not None and not 1 <= value <= sys.maxsize:
        raise ValueError(f"{name} 必须为宿主可表达的正整数")
    return value


@dataclass(slots=True)
class Reservation:
    session: str
    domain: str | None
    size: int
    delivered: bool = False
    claimed: bool = False


class MappingBudget:
    def __init__(self) -> None:
        self.objects = _limit("GHRAH_MAPPING_OBJECTS", 16)
        self.session_objects = _limit("GHRAH_MAPPING_SESSION_OBJECTS", 8)
        self.bytes = _limit("GHRAH_MAPPING_BYTES", None)
        self.session_bytes = _limit("GHRAH_MAPPING_SESSION_BYTES", None)
        self.window = min(
            value
            for value in (
                _limit("GHRAH_MAPPING_WINDOW_BYTES", MAX_MAPPING_BYTES),
                self.bytes,
                self.session_bytes,
            )
            if value is not None
        )
        self.waiters = _limit("GHRAH_MAPPING_WAITERS", 64)
        self.produce_seconds = _limit("GHRAH_MAPPING_PRODUCE_SECONDS", None)
        self.reservations: dict[str, Reservation] = {}
        self.waiting: dict[tuple[str, int], asyncio.Future] = {}

    def wake(self) -> None:
        for waiter in self.waiting.values():
            if not waiter.done():
                waiter.set_result(None)

    def cancel(self, key: tuple[str, int]) -> bool:
        waiter = self.waiting.pop(key, None)
        if waiter is not None and not waiter.done():
            waiter.set_result(None)
        return waiter is not None

    async def reserve(
        self,
        key: tuple[str, int],
        reference: str,
        domain: str | None,
        size: int,
        *,
        wait: bool,
        deadline: float,
        authorize: Callable[[], None],
    ) -> None:
        limits = (self.bytes, self.session_bytes)
        if any(limit is not None and size > limit for limit in limits):
            raise KernelFault("MAPPING_QUOTA_EXCEEDED", "快照超出映射字节配额")
        waiting = False
        try:
            async with asyncio.timeout_at(deadline):
                while True:
                    authorize()
                    if waiting and key not in self.waiting:
                        raise KernelFault("CANCELLED", "映射等待已取消")
                    held = self.reservations.values()
                    same = [record for record in held if record.session == key[0]]
                    if (
                        len(held) < self.objects
                        and len(same) < self.session_objects
                        and (
                            self.bytes is None
                            or sum(record.size for record in held) + size <= self.bytes
                        )
                        and (
                            self.session_bytes is None
                            or sum(record.size for record in same) + size <= self.session_bytes
                        )
                    ):
                        self.reservations[reference] = Reservation(key[0], domain, size)
                        return
                    if not wait or (not waiting and len(self.waiting) >= self.waiters):
                        raise KernelFault("MAPPING_QUOTA_EXCEEDED", "映射在途资源或等待队列已满")
                    self.waiting[key] = waiter = asyncio.get_running_loop().create_future()
                    waiting = True
                    await waiter
        except TimeoutError as exc:
            authorize()
            raise KernelFault("TIMED_OUT", "等待映射额度超时") from exc
        finally:
            self.waiting.pop(key, None)

    def release(self, reference: str) -> bool:
        if self.reservations.pop(reference, None) is None:
            return False
        self.wake()
        return True
