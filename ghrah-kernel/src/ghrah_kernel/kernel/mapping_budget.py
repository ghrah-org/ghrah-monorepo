# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""记录映射在途额度和 SDK 归还，实体页由宿主管理。"""

import asyncio
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass

from ..mapping_contract import MAX_MAPPING_BYTES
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
    generation: str
    delivered: bool = False
    claimed: bool = False
    request: bool = False
    producer: str | None = None
    producing: bool = True
    returned: bool = False
    closed: bool = False
    reason: str | None = None


class MappingBudget:
    def __init__(
        self, bounded: bool = False, *, on_release: Callable[[], None] | None = None
    ) -> None:
        self.on_release = on_release
        self.objects = _limit("GHRAH_MAPPING_OBJECTS", 16)
        self.session_objects = _limit("GHRAH_MAPPING_SESSION_OBJECTS", 8)
        self.bytes = _limit("GHRAH_MAPPING_BYTES", 256 << 20 if bounded else None)
        self.session_bytes = _limit("GHRAH_MAPPING_SESSION_BYTES", 128 << 20 if bounded else None)
        self.producer_bytes = _limit("GHRAH_MAPPING_PRODUCER_BYTES", 128 << 20) if bounded else None
        self.receiver_bytes = _limit("GHRAH_MAPPING_RECEIVER_BYTES", 128 << 20) if bounded else None
        self.domain_objects = _limit("GHRAH_MAPPING_DOMAIN_OBJECTS", 8) if bounded else None
        self.snapshot = (
            self.clamp(_limit("GHRAH_MAPPING_SNAPSHOT_BYTES", 64 << 20)) if bounded else None
        )
        self.window = min(
            value
            for value in (
                _limit("GHRAH_MAPPING_WINDOW_BYTES", MAX_MAPPING_BYTES),
                self.bytes,
                self.session_bytes,
                self.producer_bytes,
                self.receiver_bytes,
            )
            if value is not None
        )
        self.waiters = _limit("GHRAH_MAPPING_WAITERS", 64)
        self.produce_seconds = _limit("GHRAH_MAPPING_PRODUCE_SECONDS", None)
        self.establish_ms = _limit("GHRAH_MAPPING_ESTABLISH_MS", 5_000) if bounded else None
        self.reservations: dict[str, Reservation] = {}
        self.waiting: dict[tuple[str, int], tuple[asyncio.Future, str]] = {}

    def clamp(self, capacity: int) -> int:
        return min(
            limit
            for limit in (
                capacity,
                self.bytes,
                self.session_bytes,
                self.producer_bytes,
                self.receiver_bytes,
            )
            if limit is not None
        )

    def wake(self) -> None:
        for waiter, _ in self.waiting.values():
            if not waiter.done():
                waiter.set_result(None)

    def cancel(self, key: tuple[str, int]) -> bool:
        queued = self.waiting.pop(key, None)
        if queued is not None and not queued[0].done():
            queued[0].set_result(None)
        return queued is not None

    async def reserve(
        self,
        key: tuple[str, int],
        reference: str,
        domain: str | None,
        size: int,
        *,
        generation: str,
        producer: str | None = None,
        wait: bool,
        deadline: float,
        authorize: Callable[[], None],
    ) -> None:
        if size > self.clamp(size):
            raise KernelFault("MAPPING_QUOTA_EXCEEDED", "快照超出映射字节配额")
        waiting = False
        try:
            async with asyncio.timeout_at(deadline):
                while True:
                    authorize()
                    if waiting and key not in self.waiting:
                        raise KernelFault("CANCELLED", "映射等待已取消")
                    if asyncio.get_running_loop().time() >= deadline:
                        raise KernelFault("TIMED_OUT", "等待映射额度超时")
                    held = self.reservations.values()
                    same = [record for record in held if record.session == key[0]]
                    if (
                        self.fits(held, size, self.objects, self.bytes)
                        and self.fits(same, size, self.session_objects, self.session_bytes)
                        and self.domain_fits(held, domain, producer, size)
                    ):
                        self.reservations[reference] = Reservation(
                            key[0], domain, size, generation, producer=producer
                        )
                        return
                    if not wait or (not waiting and len(self.waiting) >= self.waiters):
                        raise KernelFault("MAPPING_QUOTA_EXCEEDED", "映射在途资源或等待队列已满")
                    waiter = asyncio.get_running_loop().create_future()
                    self.waiting[key] = (waiter, generation)
                    waiting = True
                    await waiter
        except TimeoutError as exc:
            authorize()
            raise KernelFault("TIMED_OUT", "等待映射额度超时") from exc
        finally:
            self.waiting.pop(key, None)

    @staticmethod
    def fits(records, size, objects, byte_limit):
        return len(records) < objects and (
            byte_limit is None or sum(record.size for record in records) + size <= byte_limit
        )

    def domain_fits(self, held, domain, producer, size):
        if self.domain_objects is None:
            return True
        writers = [record for record in held if record.producing and record.producer == producer]
        readers = [record for record in held if record.domain == domain]
        return self.fits(writers, size, self.domain_objects, self.producer_bytes) and self.fits(
            readers, size, self.domain_objects, self.receiver_bytes
        )

    def release(self, reference: str) -> bool:
        if self.reservations.pop(reference, None) is None:
            return False
        self.wake()
        if self.on_release is not None:
            self.on_release()
        return True
