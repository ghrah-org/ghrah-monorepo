# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""从 Scheme 许可派生一次性的宿主共享映射交付。"""

import asyncio
import errno
import math
import os
import sys
from contextlib import suppress
from dataclasses import dataclass

from ..context import ProviderContext
from ..mapping import (
    DELIVERY_SECONDS,
    mapping_resource_error,
)
from ..mapping_contract import (
    MAPPING_VERSION,
    MAX_MAPPING_BYTES,
    MAX_MAPPING_OFFSET,
    SHARED_MAPPING,
)
from .mapping_budget import MappingBudget
from .mapping_policy import Admission, MappingPolicy
from .mapping_protocol import MappingProtocol, reader_capabilities
from .mapping_settlement import Holding, MappingSettlement
from .rpc_results import Frozen
from .tables import Domain, Handle, KernelFault, Session


@dataclass(slots=True)
class Grant:
    reference: str
    session: Session
    source: Handle
    domain: Domain
    host_handle: int
    admission: Admission
    mode: str | None = None
    deadline: float = math.inf
    transfer: str | None = None
    delivered: bool = False
    offer: object | None = None
    freezing: bool = False
    production: asyncio.Task | None = None
    expiry: asyncio.TimerHandle | None = None
    fault: KernelFault | None = None
    protocol_version: int | None = None
    frozen: Frozen | None = None


class Mappings:
    def __init__(self, kernel):
        self.kernel = kernel
        self.pending: dict[tuple[str, int], Grant] = {}
        trial_requested = os.getenv("GHRAH_SHARED_MAPPING") == "1"
        self.shared_enabled = (
            sys.platform == "linux" and trial_requested and os.path.isdir("/proc/self/fd")
        )
        self.budget = MappingBudget(
            self.shared_enabled, on_release=kernel.processes.schedule_collection
        )
        self.protocol = MappingProtocol(self)
        self.settlement = MappingSettlement(self.budget, self.protocol.settled)
        legacy_default = "0" if trial_requested else "1"
        self.legacy_enabled = os.getenv("GHRAH_SHARED_MAPPING_LEGACY", legacy_default) == "1"
        self.windows = sys.platform == "win32" and os.getenv("GHRAH_WINDOWS_MAPPING") == "1"
        self.host = None
        if self.windows:
            from .. import windows_mapping

            self.host = windows_mapping
        elif sys.platform == "linux":
            from .. import linux_mapping

            self.host = linux_mapping
        self.policy = MappingPolicy(
            self, self.host is not None and (self.shared_enabled or self.legacy_enabled)
        )

    def capabilities(self, session=None):
        if self.policy.state == "enabled" and self.legacy_allowed(session):
            return {"mapping_v2": {"window_bytes": self.budget.window}}
        return {}

    def legacy_allowed(self, session):
        return (
            self.legacy_enabled
            and self.host is not None
            and (not self.windows or (session is not None and session.domain_id is not None))
            and (session is None or SHARED_MAPPING not in session.hello)
        )

    def negotiate(self, session, offered):
        selection = reader_capabilities(self, session, offered)
        if session.role == "bootstrap":
            selection["mapping_policy_version"] = MAPPING_VERSION
        return selection

    def stats(self):
        reservations = tuple(self.budget.reservations.values())
        return {
            "rpc_requests": len(self.kernel.calls.requests.pending),
            "rpc_request_writers": sum(
                call.upload.wrote and not call.upload.ready.is_set()
                for call in self.kernel.calls.requests.pending.values()
            ),
            "rpc_requests_created": self.kernel.calls.requests.created,
            "rpc_results": len(self.kernel.calls.results.items),
            "rpc_result_bytes": self.kernel.calls.results.used,
            "rpc_results_created": self.kernel.calls.results.created,
            "pending_mappings": len(self.pending),
            "mapping_waiters": len(self.budget.waiting),
            "mapping_reserved_bytes": sum(record.size for record in reservations),
            "mapping_producing_bytes": sum(
                record.size for record in reservations if record.producing
            ),
            "mapping_receiver_held_bytes": sum(
                record.size for record in reservations if record.delivered
            ),
            "mapping_awaiting_host_release_bytes": sum(
                record.size for record in reservations if record.closed
            ),
            "mapping_delivered": sum(record.delivered for record in reservations),
            "mapping_delivery_unknown": sum(
                record.delivered and not record.claimed for record in reservations
            ),
        }

    def check_source(self, session, source, admission, frozen=None):
        self.policy.check(admission)
        if self.kernel._closing:
            raise KernelFault("SHUTTING_DOWN", "内核已关闭映射接纳")
        if frozen is None:
            self.kernel.source_live(session, source)
        else:
            frozen.check(self.kernel, session)

    def check(self, grant):
        if grant.fault is not None:
            raise grant.fault
        self.check_source(grant.session, grant.source, grant.admission, grant.frozen)
        if asyncio.get_running_loop().time() >= grant.deadline:
            raise KernelFault("TIMED_OUT", "映射建立超时")

    def close(self, key, fault=None):
        grant = self.pending.pop(key, None)
        if grant is None:
            return
        grant.fault = fault or KernelFault("MAPPING_UNAVAILABLE", "映射交付已结束")
        if grant.expiry is not None:
            grant.expiry.cancel()
        if grant.offer is not None:
            grant.offer.close()
        if grant.production is not None and not grant.production.done():
            grant.production.cancel()
        self.host.close_handle(grant.host_handle)
        if grant.reference in self.settlement.holdings:
            reason = "awaiting_return" if grant.delivered else grant.fault.code
            self.settlement.close(grant.reference, reason)
        elif not grant.freezing and (not grant.delivered or grant.mode is None):
            self.budget.release(grant.reference)

    def expire(self, key, grant):
        try:
            self.check(grant)
        except KernelFault as exc:
            self.close(key, exc)
        else:
            self.close(key, KernelFault("TIMED_OUT", "映射交付超时"))

    def invalidate(self):
        self.protocol.prune()
        self.kernel.calls.results.prune()
        self.kernel.calls.requests.prune()
        for key, grant in list(self.pending.items()):
            try:
                self.check(grant)
            except KernelFault as exc:
                self.close(key, exc)
        for reference, held in list(self.budget.reservations.items()):
            if (
                not self.shared_enabled
                and held.delivered
                and held.domain
                and self.kernel.processes.get(held.domain).reaped
            ):
                self.budget.release(reference)
        self.budget.wake()

    def disposition(self, session, meta):
        if "cancel_mapping" in meta:
            request_id = meta["cancel_mapping"]
            if type(request_id) is not int or request_id < 1:
                raise KernelFault("INVALID_ARGUMENT", "映射请求编号无效")
            return {"cancelled": self.cancel((session.session_id, request_id))}
        claiming = "claim_mapping" in meta
        reference = meta["claim_mapping" if claiming else "release_mapping"]
        if not isinstance(reference, str):
            raise KernelFault("INVALID_ARGUMENT", "映射引用无效")
        record = self.budget.reservations.get(reference)
        if record is None:
            if claiming:
                raise KernelFault("MAPPING_DELIVERY_UNKNOWN", "未能确认映射领取")
            return {"released": self.settlement.return_finished(session.session_id, reference)}
        if record.request or record.session != session.session_id or not record.delivered:
            raise KernelFault("ACCESS_DENIED", "映射未交付给本会话")
        if claiming:
            record.claimed = True
            return {"claimed": True}
        if reference in self.settlement.holdings:
            if record.returned:
                return {"released": False}
            record.returned = True
            self.settlement.try_settle(reference)
            return {"released": True}
        return {"released": self.budget.release(reference)}

    def cancel(self, key):
        cancelled = self.budget.cancel(key)
        grant = self.pending.get(key)
        if grant is not None and not grant.delivered:
            self.close(key, KernelFault("CANCELLED", "映射请求已取消"))
            return True
        return cancelled

    async def dispatch(self, session, request):
        meta = request.meta
        if meta["op"] == SHARED_MAPPING:
            return await self.protocol.dispatch(session, request)
        if not self.legacy_allowed(session):
            raise KernelFault("NOT_SUPPORTED", "当前会话未启用宿主共享映射")
        if any(key in meta for key in ("cancel_mapping", "claim_mapping", "release_mapping")):
            return self.disposition(session, meta)
        return await self.create(session, request)

    async def create(
        self,
        session,
        request,
        *,
        protocol_version=None,
        admission=None,
        mapping_meta=None,
        mapping_payload=None,
        frozen=None,
    ):
        if admission is None:
            admission = self.policy.start()
        self.policy.check(admission)
        meta = request.meta if mapping_meta is None else mapping_meta
        payload = request.opaque_payload if mapping_meta is None else mapping_payload
        if frozen is None:
            source, obj, scheme = self.kernel._target(session, meta["handle"])
        else:
            frozen.check(self.kernel, session)
            source = self.kernel.references.nodes[frozen.invocation.source]
            obj = frozen.obj
            scheme = self.kernel.schemes[obj.scheme_id]
        action, capacity, offset = meta["action"], meta["capacity"], meta.get("offset", 0)
        mode, version = meta.get("mapping_mode"), meta.get("version")
        transfer = meta.get("mapping_transfer")
        if self.windows and mode is None:
            raise KernelFault("NOT_SUPPORTED", "Windows 共享映射要求正式扩展")
        if not isinstance(action, str) or action not in source.actions:
            raise KernelFault("ACCESS_DENIED", "句柄不允许该映射动作")
        if scheme.domain_id is None:
            raise KernelFault("NOT_SUPPORTED", "内建方案不支持映射")
        if protocol_version is not None and frozen is None:
            if not scheme.mapping_actions:
                raise KernelFault("NOT_SUPPORTED", "目标方案未协商共享映射生产能力")
            if action not in scheme.mapping_actions:
                raise KernelFault("ACCESS_DENIED", "该 Scheme 动作未声明可映射")
        if (
            type(capacity) is not int
            or not 1 <= capacity <= (MAX_MAPPING_BYTES if mode is None else sys.maxsize)
            or type(offset) is not int
            or not 0 <= offset <= MAX_MAPPING_OFFSET
            or mode not in (None, "snapshot", "window")
            or (version is not None and not self.valid_version(version))
            or (mode == "window" and not self.valid_version(transfer))
        ):
            raise KernelFault("INVALID_ARGUMENT", "映射窗口大小或偏移无效")
        if self.shared_enabled:
            maximum = self.budget.window if mode == "window" else self.budget.snapshot
            if capacity > maximum:
                raise KernelFault("MAPPING_QUOTA_EXCEEDED", "申请容量超过单份映射上限")
        elif mode == "window":
            capacity = min(capacity, self.budget.window)
        deadline = meta.get("deadline", math.inf)
        if "deadline" in meta and (
            type(deadline) not in (int, float) or not math.isfinite(deadline)
        ):
            raise KernelFault("INVALID_ARGUMENT", "映射截止时间无效")
        if deadline <= asyncio.get_running_loop().time():
            raise KernelFault("TIMED_OUT", "映射截止时间已到")
        domain = self.kernel.processes.get(scheme.domain_id)
        key = (session.session_id, request.req_id)
        reference = f"{admission.identifier}:{self.kernel.new_id('mapping')}"
        deadline = min(deadline, source.expiry)
        if self.budget.establish_ms is not None:
            deadline = min(
                deadline, asyncio.get_running_loop().time() + self.budget.establish_ms / 1000
            )
        await self.budget.reserve(
            key,
            reference,
            session.domain_id,
            capacity,
            generation=admission.identifier,
            producer=domain.domain_id,
            wait=mode is not None,
            deadline=deadline,
            authorize=lambda: self.check_source(session, source, admission, frozen),
        )
        try:
            fd = self.host.allocate(capacity)
            if self.shared_enabled:
                try:
                    lease = self.host.Lease(fd)
                except BaseException:
                    self.host.close_handle(fd)
                    raise
                formal_transfer = (
                    transfer if protocol_version is not None and mode == "window" else None
                )
                self.settlement.holdings[reference] = Holding(lease, formal_transfer)
        except OSError as exc:
            self.budget.release(reference)
            raise self.host_fault("分配", exc) from exc
        grant = Grant(
            reference,
            session,
            source,
            domain,
            fd,
            admission,
            mode=mode,
            deadline=deadline,
            transfer=transfer,
            protocol_version=protocol_version,
            frozen=frozen,
        )
        self.pending[key] = grant
        loop = asyncio.get_running_loop()
        obj.pins += 1
        prepared = False
        try:
            grant.offer = self.host.Offer()
            grant.expiry = loop.call_at(deadline, self.expire, key, grant)
            grant.production = asyncio.create_task(
                self.produce(
                    grant,
                    scheme.scheme_id,
                    obj.provider_object_id,
                    action,
                    capacity,
                    offset,
                    payload,
                )
            )
            try:
                result = await grant.production
            except asyncio.CancelledError:
                if grant.fault is not None:
                    raise grant.fault from None
                raise
            self.check(grant)
            length, eof = result.get("length"), result.get("eof")
            if type(length) is not int or not 0 <= length <= capacity or type(eof) is not bool:
                raise KernelFault("PROTOCOL_ERROR", "Provider 返回无效的映射窗口")
            if frozen is not None and (
                length != capacity or eof != (offset + length == frozen.ref["length"])
            ):
                raise KernelFault("PROTOCOL_ERROR", "结果窗口长度或结束标志无效")
            if length == 0 and not eof:
                raise KernelFault("PROTOCOL_ERROR", "映射窗口没有前进")
            if offset + length > MAX_MAPPING_OFFSET:
                raise KernelFault("INVALID_ARGUMENT", "映射累计偏移超出协议范围")
            actual_version = result.get("version")
            if mode == "window" and not self.valid_version(actual_version):
                raise KernelFault("PROTOCOL_ERROR", "Provider 未声明映射资源版本")
            if (
                protocol_version is not None
                and mode == "snapshot"
                and (not eof or not self.valid_version(actual_version))
            ):
                raise KernelFault("PROTOCOL_ERROR", "Provider 未返回带版本的完整快照")
            if version is not None and version != actual_version:
                raise KernelFault("STALE_REFERENCE", "映射资源版本已改变")
            holding = self.settlement.holdings.get(reference)
            if holding is not None and not holding.lease.released():
                raise KernelFault("MAPPING_UNAVAILABLE", "生产方未释放宿主写入租约")
            await self.freeze(grant, length)
            self.budget.reservations[reference].producing = False
            self.budget.wake()
            grant.offer.close()
            grant.offer = self.host.Offer()
            grant.expiry.cancel()
            grant.expiry = loop.call_at(
                min(deadline, loop.time() + DELIVERY_SECONDS), self.expire, key, grant
            )
            receipt = {"data_offer": grant.offer.metadata(), "length": length, "eof": eof}
            if mode is not None:
                receipt.update(reference=reference, version=actual_version)
            if protocol_version is not None and mode == "window":
                self.protocol.issued(transfer, length, eof, actual_version)
                receipt.update(transfer=transfer, offset=offset)
            prepared = True
            return receipt
        except KernelFault as exc:
            self.close(key, exc)
            raise
        except OSError as exc:
            fault = self.host_fault("准备", exc)
            self.close(key, fault)
            raise fault from exc
        finally:
            if not prepared:
                self.close(key)
            obj.pins -= 1
            await self.kernel._release(obj)

    async def freeze(self, grant: Grant, length: int) -> None:
        grant.freezing = True
        try:
            published = await self.host.freeze(grant.host_handle, length)
        except OSError as exc:
            if exc.errno == errno.EBUSY:
                raise KernelFault("MAPPING_UNAVAILABLE", "Provider 未释放可写视图") from exc
            raise
        finally:
            grant.freezing = False
            if grant.fault is not None:
                self.budget.release(grant.reference)
        try:
            self.check(grant)
        except KernelFault:
            if self.windows:
                self.host.close_handle(published)
            raise
        if self.windows:
            self.host.close_handle(grant.host_handle)
            grant.host_handle = published

    @staticmethod
    def valid_version(version):
        return isinstance(version, str) and 0 < len(version.encode()) <= 128

    @staticmethod
    def host_fault(phase, exc):
        code = (
            "MAPPING_RESOURCE_EXHAUSTED" if mapping_resource_error(exc) else "MAPPING_UNAVAILABLE"
        )
        return KernelFault(code, f"宿主映射{phase}失败: {exc.strerror}")

    async def produce(self, grant, scheme_id, provider_object, action, capacity, offset, payload):
        context = ProviderContext(
            grant.session.principal,
            grant.session.session_id,
            grant.session.domain_id,
            grant.session.resolution_scope,
            scheme_id,
            provider_object,
            grant.reference,
            grant.deadline if math.isfinite(grant.deadline) else None,
            grant.transfer,
        ).to_dict()
        extension = {}
        if grant.frozen is not None:
            extension.update(
                result_invocation=grant.frozen.invocation.invocation_id,
                result_reference=grant.frozen.ref["reference"],
            )
        if grant.protocol_version is not None:
            extension["protocol_version"] = grant.protocol_version

        def prepare(_):
            self.check(grant)
            try:
                self.arm(grant, grant.domain.process, write=True)
            except OSError as exc:
                raise self.host_fault("生产交接", exc) from exc

        try:
            reply = await self.kernel._rpc(
                grant.domain,
                {
                    "op": "map",
                    "scheme_id": scheme_id,
                    "provider_object_id": provider_object,
                    "invocation_id": grant.reference,
                    "action": action,
                    "capacity": capacity,
                    "offset": offset,
                    "data_offer": grant.offer.metadata(),
                    "context": context,
                    **extension,
                },
                payload,
                prepare=prepare,
                reply_timeout=(
                    None
                    if self.shared_enabled
                    else 2
                    if grant.mode is None
                    else self.budget.produce_seconds
                ),
            )
            response = self.kernel._require_ok(reply)
            if grant.offer.task is None or not await grant.offer.task:
                raise KernelFault("MAPPING_UNAVAILABLE", "Provider 未领取待写入对象")
            return response
        except asyncio.CancelledError, KernelFault:
            self.kernel.maintain(self.cancel_provider(grant, scheme_id))
            raise

    async def cancel_provider(self, grant, scheme_id):
        with suppress(ConnectionError, OSError, TimeoutError):
            await grant.domain.peer.exchange(
                {"op": "cancel", "scheme_id": scheme_id, "invocation_id": grant.reference},
                timeout=0.2,
            )

    def delivery(self, session, request, reply):
        if (
            request.meta.get("op") not in ("map", SHARED_MAPPING)
            or reply.error is not None
            or "data_offer" not in reply.meta
        ):
            return reply
        if request.meta.get("operation") == "rpc_reserve":
            call = self.kernel.calls.owned(session, reply.meta["invocation_id"])
            self.kernel.calls.requests.arm(call, write=True)
            return reply
        key = (session.session_id, request.req_id)
        grant = self.pending.get(key)
        if grant is None:
            reason = self.settlement.end_reason(reply.meta.get("reference"))
            if reason == "MAPPING_DRAIN_TIMED_OUT":
                raise KernelFault(reason, "映射排空期已结束")
            raise KernelFault("MAPPING_UNAVAILABLE", "映射领取已结束")
        self.check(grant)
        process = (
            self.kernel.processes.get(session.domain_id).process if session.domain_id else None
        )
        try:
            self.arm(grant, process).add_done_callback(lambda task: self.delivered(key, task))
        except OSError as exc:
            fault = self.host_fault("交接", exc)
            self.close(key, fault)
            raise fault from exc
        return reply

    def arm(self, grant, process, *, write=False):
        holding = self.settlement.holdings.get(grant.reference)
        fd = grant.host_handle if holding is None else holding.lease.prepare(write=write)

        def delivered():
            if holding is not None:
                holding.lease.stop_sending()
            if not write:
                self.mark_delivered(grant)

        return grant.offer.arm(fd, process, lambda: self.check(grant), delivered, write=write)

    def mark_delivered(self, grant):
        grant.delivered = True
        self.budget.reservations[grant.reference].delivered = True

    def delivered(self, key, task):
        if not task.cancelled():
            task.exception()
        self.close(key)

    def aclose(self):
        self.policy.disable(0)
        for key in list(self.pending):
            self.close(key)
        self.budget.wake()
