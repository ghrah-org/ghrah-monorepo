# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按原调用保存冻结结果的身份。Kernel 不持有或解释业务正文。"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..rpc_payload import (
    REFERENCE,
    RESULT_FAULT,
    RPC_PAYLOAD,
    Limits,
    reference_error,
    valid_versioned_ref,
)
from .rpc_payload import active
from .tables import Domain, Invocation, KernelFault, ObjectRecord, Session

if TYPE_CHECKING:
    from .runtime import Kernel


@dataclass(slots=True)
class Frozen:
    invocation: Invocation
    domain: Domain
    obj: ObjectRecord
    ref: dict
    timer: asyncio.TimerHandle

    def check(self, kernel: Kernel, session: Session) -> None:
        """校验原观察者、授权链、实例和冻结寿命，关闭源句柄不取消已有调用。"""
        call = self.invocation
        if (
            call.owner is not session
            or not session.active
            or not call.observed
            or call.frozen is not self
        ):
            raise KernelFault("STALE_REFERENCE", "结果观察已结束")
        kernel.references.check(kernel.references.nodes[call.source])
        if self.domain.reaped or self.domain.state not in ("ready", "draining"):
            raise KernelFault("STALE_REFERENCE", "结果服务实例已结束")
        if self.timer.when() <= asyncio.get_running_loop().time():
            raise KernelFault("RESULT_EXPIRED", "结果已过保留期")


class Results:
    """集中管理冻结结果的额度、回收和交付资格。"""

    def __init__(self, kernel: Kernel):
        self.kernel = kernel
        self.limits = Limits.load()
        self.used = 0
        self.items: dict[str, Frozen] = {}
        self.created = 0

    def accept(
        self, call: Invocation, domain: Domain, obj: ObjectRecord, sent: dict, reply
    ) -> str | None:
        """只接受这次派发明确协商过的版本，返回错误码时不重放业务。"""
        hint = sent.get(RPC_PAYLOAD, {})
        generation = hint.get("admission_generation")
        if RESULT_FAULT in reply.meta:
            if (
                not generation
                or reply.error is not None
                or reply.opaque_payload is not None
                or REFERENCE in reply.meta
                or reply.meta[RESULT_FAULT] != "MAPPING_QUOTA_EXCEEDED"
            ):
                return "PROTOCOL_ERROR"
            call.result_fault = reply.meta[RESULT_FAULT]
            return None
        code = reference_error(reply, "result", allowed=bool(generation), generation=generation)
        if code:
            return code
        ref = reply.meta[REFERENCE]
        if not valid_versioned_ref(ref):
            return "PROTOCOL_ERROR"
        fault = None
        if not call.observed or not call.owner.active or call.terminal.is_set() or call.stop_reason:
            fault = "STALE_REFERENCE"
        elif not active(self.kernel, call.owner):
            fault = "MAPPING_ADMISSION_CLOSED"
        elif self.used + ref["length"] > self.limits.size or len(self.items) >= self.limits.objects:
            fault = "MAPPING_QUOTA_EXCEEDED"
        if fault:
            call.result_fault = fault
            self.kernel.maintain(self._discard(domain, call.invocation_id))
            return None
        timer = asyncio.get_running_loop().call_later(
            self.limits.lifetime, self.drop, call, "RESULT_EXPIRED"
        )
        call.frozen = Frozen(call, domain, obj, ref, timer)
        obj.pins += 1
        self.items[call.invocation_id] = call.frozen
        self.used += ref["length"]
        self.created += 1
        return None

    async def _discard(self, domain, key):
        if not domain.reaped:
            with suppress(TimeoutError, OSError, ConnectionError):
                await domain.peer.exchange(
                    {"op": "release_result", "invocation_id": key}, timeout=2
                )

    def drop(self, call: Invocation, reason: str = "STALE_REFERENCE") -> None:
        """停止新领取，已交接的视图继续由映射账本追踪。"""
        frozen = self.items.pop(call.invocation_id, None)
        if frozen is None:
            return
        call.frozen = None
        call.result_fault = reason
        frozen.timer.cancel()
        self.used -= frozen.ref["length"]
        frozen.obj.pins -= 1
        self.kernel.maintain(self._discard(frozen.domain, call.invocation_id))
        self.kernel.maintain(self.kernel._release(frozen.obj))
        mappings = self.kernel.mappings
        for key, transfer in list(mappings.protocol.transfers.items()):
            if transfer.frozen is frozen:
                mappings.protocol.transfers.pop(key)
                if transfer.key is not None:
                    mappings.cancel(transfer.key)
        mappings.budget.wake()

    def prune(self) -> None:
        """在授权变化、实例退出和安装代关闭时结束未领取的结果。"""
        for frozen in list(self.items.values()):
            call = frozen.invocation
            try:
                frozen.check(self.kernel, call.owner)
                if self.kernel.mappings.policy.state == "disabled":
                    raise KernelFault("MAPPING_ADMISSION_CLOSED", "映射已停用")
            except KernelFault as exc:
                self.drop(call, exc.code)

    def resolve(self, session: Session, identifier: str) -> Frozen:
        """每次新领取从原调用重新核准，不接受调用者指定动作或来源。"""
        call = self.kernel.calls.owned(session, identifier)
        if not call.terminal.is_set() or call.frozen is None:
            raise KernelFault(call.result_fault or "STALE_REFERENCE", "没有可领取的结果")
        frozen = call.frozen
        frozen.check(self.kernel, session)
        if not active(self.kernel, session):
            raise KernelFault("MAPPING_ADMISSION_CLOSED", "调用所属接纳代已停用")
        return frozen
