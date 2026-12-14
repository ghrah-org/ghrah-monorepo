# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""分开记录 SDK 归还和宿主释放，为原会话保留有限终态。"""

import asyncio
from dataclasses import dataclass

from .tables import KernelFault


@dataclass(slots=True)
class Holding:
    lease: object
    transfer: str | None


class MappingSettlement:
    def __init__(self, budget, on_settled):
        self.budget = budget
        self.on_settled = on_settled
        self.holdings: dict[str, Holding] = {}
        self.finished: dict[str, tuple[float, str, dict, str | None]] = {}
        self.poll: asyncio.TimerHandle | None = None

    @staticmethod
    def status(record, *, settled=False):
        return {
            "reserved_bytes": 0 if settled else record.size,
            "host_delivered": record.delivered,
            "sdk_confirmed": record.claimed,
            "sdk_returned": record.returned,
            "host_released": settled,
            "release_evidence": "host_lease_closed" if settled else None,
            "end_reason": record.reason,
        }

    def query(self, session, reference):
        if not isinstance(reference, str):
            raise KernelFault("INVALID_ARGUMENT", "映射引用无效")
        self.prune()
        record = self.budget.reservations.get(reference)
        if record is not None and reference in self.holdings:
            owner, status = record.session, self.status(record)
        elif reference in self.finished:
            _, owner, status, _ = self.finished[reference]
        else:
            raise KernelFault("MAPPING_DELIVERY_UNKNOWN", "映射记录不可查询")
        if owner != session:
            raise KernelFault("ACCESS_DENIED", "映射不属于本会话")
        return status.copy()

    def return_finished(self, session, reference):
        self.prune()
        finished = self.finished.get(reference)
        if finished is None:
            return False
        _, owner, status, transfer = finished
        if owner != session:
            raise KernelFault("ACCESS_DENIED", "映射不属于本会话")
        if not status["host_delivered"] or status["sdk_returned"]:
            return False
        status.update(sdk_returned=True, end_reason="returned")
        if transfer is not None:
            self.on_settled(transfer, True, True)
        return True

    def end_reason(self, reference):
        live = self.budget.reservations.get(reference)
        if live is not None:
            return live.reason
        finished = self.finished.get(reference)
        return finished[2]["end_reason"] if finished is not None else None

    def prune(self):
        now = asyncio.get_running_loop().time()
        while self.finished:
            key = next(iter(self.finished))
            expiry = self.finished[key][0]
            if expiry > now and len(self.finished) <= 256:
                break
            del self.finished[key]

    def close(self, reference, reason):
        holding = self.holdings[reference]
        holding.lease.stop_sending()
        record = self.budget.reservations[reference]
        record.closed, record.reason = True, reason
        if not self.try_settle(reference) and self.poll is None:
            self.poll = asyncio.get_running_loop().call_later(0.05, self.check_closed)

    def try_settle(self, reference):
        record = self.budget.reservations[reference]
        holding = self.holdings[reference]
        if not record.closed or not holding.lease.released():
            return False
        self.holdings.pop(reference)
        holding.lease.close()
        if record.delivered:
            record.reason = "returned" if record.returned else "host_release_without_return"
        if record.request:
            # 请求仅由目标实例归还，通过原调用查状态，不进入通用领取账本。
            self.budget.release(reference)
            return True
        loop = asyncio.get_running_loop()
        self.finished[reference] = (
            loop.time() + 60,
            record.session,
            self.status(record, settled=True),
            holding.transfer,
        )
        self.prune()
        self.budget.release(reference)
        if holding.transfer is not None:
            self.on_settled(holding.transfer, record.delivered, record.returned)
        return True

    def check_closed(self):
        self.poll = None
        remains = False
        for reference in list(self.holdings):
            if self.budget.reservations[reference].closed and not self.try_settle(reference):
                remains = True
        if remains:
            self.poll = asyncio.get_running_loop().call_later(0.05, self.check_closed)

    def reconcile(self):
        if self.poll is not None:
            self.poll.cancel()
        self.check_closed()

    def aclose(self):
        self.reconcile()
        if self.poll is not None:
            self.poll.cancel()
        for holding in self.holdings.values():
            holding.lease.close()
        self.holdings.clear()
