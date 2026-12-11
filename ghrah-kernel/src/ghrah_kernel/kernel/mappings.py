# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""从 Scheme 许可派生一次性的宿主共享映射交付。"""

import asyncio
import errno
import math
import os
import secrets
import socket
import sys
from contextlib import suppress
from dataclasses import dataclass

from ..context import ProviderContext
from ..mapping import (
    DELIVERY_SECONDS,
    MAX_MAPPING_BYTES,
    MAX_MAPPING_OFFSET,
    mapping_resource_error,
    offer_descriptor,
)
from .mapping_budget import MappingBudget
from .tables import Domain, Handle, KernelFault, Session

# Linux fcntl UAPI，Python 构建的系统头不一定导出这些常量。
_F_ADD_SEALS = 1033
_FIXED_SIZE = 0x0006  # F_SEAL_SHRINK | F_SEAL_GROW
_FREEZE = 0x0009  # F_SEAL_WRITE | F_SEAL_SEAL


class Offer:
    def __init__(self):
        self.address = f"ghrah-map-{secrets.token_hex(16)}"
        self.token = secrets.token_bytes(32)
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.task: asyncio.Task | None = None
        try:
            self.socket.setblocking(False)
            self.socket.bind("\0" + self.address)
            self.socket.listen(4)
        except BaseException:
            self.socket.close()
            raise

    def metadata(self):
        return {"address": self.address, "token": self.token.hex(), "kernel_pid": os.getpid()}

    def arm(self, fd, pid, authorize, delivered=None):
        self.task = asyncio.create_task(
            offer_descriptor(self.socket, self.token, fd, pid, authorize, delivered)
        )
        return self.task

    def close(self):
        self.socket.close()
        if self.task is not None and not self.task.done():
            self.task.cancel()


@dataclass(slots=True)
class Grant:
    reference: str
    session: Session
    source: Handle
    domain: Domain
    fd: int
    mode: str | None = None
    deadline: float = math.inf
    transfer: str | None = None
    delivered: bool = False
    offer: Offer | None = None
    production: asyncio.Task | None = None
    expiry: asyncio.TimerHandle | None = None
    fault: KernelFault | None = None


class Mappings:
    def __init__(self, kernel):
        self.kernel = kernel
        self.pending: dict[tuple[str, int], Grant] = {}
        self.budget = MappingBudget()

    def capabilities(self):
        if sys.platform != "linux":
            return {}
        return {"mapping_v2": {"window_bytes": self.budget.window}}

    def stats(self):
        reservations = tuple(self.budget.reservations.values())
        return {
            "pending_mappings": len(self.pending),
            "mapping_waiters": len(self.budget.waiting),
            "mapping_reserved_bytes": sum(record.size for record in reservations),
            "mapping_delivered": sum(record.delivered for record in reservations),
            "mapping_delivery_unknown": sum(
                record.delivered and not record.claimed for record in reservations
            ),
        }

    def check_source(self, session, source):
        if self.kernel.shutdown.active or self.kernel._closing:
            raise KernelFault("SHUTTING_DOWN", "内核已关闭映射接纳")
        self.kernel.source_live(session, source)

    def check(self, grant):
        if grant.fault is not None:
            raise grant.fault
        self.check_source(grant.session, grant.source)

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
        os.close(grant.fd)
        if not grant.delivered or grant.mode is None:
            self.budget.release(grant.reference)

    def expire(self, key, grant):
        try:
            self.check(grant)
        except KernelFault as exc:
            self.close(key, exc)
        else:
            self.close(key, KernelFault("TIMED_OUT", "映射交付超时"))

    def invalidate(self):
        for key, grant in list(self.pending.items()):
            try:
                self.check(grant)
            except KernelFault as exc:
                self.close(key, exc)
        for reference, held in list(self.budget.reservations.items()):
            if held.delivered and held.domain and self.kernel.processes.get(held.domain).reaped:
                self.budget.release(reference)
        self.budget.wake()

    def disposition(self, session, meta):
        if "cancel_mapping" in meta:
            request_id = meta["cancel_mapping"]
            if type(request_id) is not int or request_id < 1:
                raise KernelFault("INVALID_ARGUMENT", "映射请求编号无效")
            key = (session.session_id, request_id)
            cancelled = self.budget.cancel(key)
            grant = self.pending.get(key)
            if grant is not None and not grant.delivered:
                self.close(key, KernelFault("CANCELLED", "映射请求已取消"))
                cancelled = True
            return {"cancelled": cancelled}
        claiming = "claim_mapping" in meta
        reference = meta["claim_mapping" if claiming else "release_mapping"]
        if not isinstance(reference, str):
            raise KernelFault("INVALID_ARGUMENT", "映射引用无效")
        record = self.budget.reservations.get(reference)
        if record is None:
            if claiming:
                raise KernelFault("MAPPING_DELIVERY_UNKNOWN", "未能确认映射领取")
            return {"released": False}
        if record.session != session.session_id or not record.delivered:
            raise KernelFault("ACCESS_DENIED", "映射未交付给本会话")
        if claiming:
            record.claimed = True
            return {"claimed": True}
        return {"released": self.budget.release(reference)}

    async def create(self, session, request):
        if sys.platform != "linux":
            raise KernelFault("NOT_SUPPORTED", "共享映射目前支持 Linux")
        from fcntl import fcntl

        meta = request.meta
        if any(key in meta for key in ("cancel_mapping", "claim_mapping", "release_mapping")):
            return self.disposition(session, meta)
        source, obj, scheme = self.kernel._target(session, meta["handle"])
        action, capacity, offset = meta["action"], meta["capacity"], meta.get("offset", 0)
        mode, version = meta.get("mapping_mode"), meta.get("version")
        transfer = meta.get("mapping_transfer")
        if not isinstance(action, str) or action not in source.actions:
            raise KernelFault("ACCESS_DENIED", "句柄不允许该映射动作")
        if scheme.domain_id is None:
            raise KernelFault("NOT_SUPPORTED", "内建方案不支持映射")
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
        if mode == "window":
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
        reference = self.kernel.new_id("mapping")
        deadline = min(deadline, source.expiry)
        await self.budget.reserve(
            key,
            reference,
            session.domain_id,
            capacity,
            wait=mode is not None,
            deadline=deadline,
            authorize=lambda: self.check_source(session, source),
        )
        try:
            fd = os.memfd_create("ghrah-map", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        except OSError as exc:
            self.budget.release(reference)
            raise self.host_fault("分配", exc) from exc
        grant = Grant(
            reference, session, source, domain, fd, mode=mode, deadline=deadline, transfer=transfer
        )
        self.pending[key] = grant
        loop = asyncio.get_running_loop()
        obj.pins += 1
        prepared = False
        try:
            os.ftruncate(fd, capacity)
            fcntl(fd, _F_ADD_SEALS, _FIXED_SIZE)
            grant.offer = Offer()
            grant.expiry = loop.call_at(deadline, self.expire, key, grant)
            grant.production = asyncio.create_task(
                self.produce(
                    grant,
                    scheme.scheme_id,
                    obj.provider_object_id,
                    action,
                    capacity,
                    offset,
                    request.opaque_payload,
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
            if length == 0 and not eof:
                raise KernelFault("PROTOCOL_ERROR", "映射窗口没有前进")
            if offset + length > MAX_MAPPING_OFFSET:
                raise KernelFault("INVALID_ARGUMENT", "映射累计偏移超出协议范围")
            actual_version = result.get("version")
            if mode == "window" and not self.valid_version(actual_version):
                raise KernelFault("PROTOCOL_ERROR", "Provider 未声明映射资源版本")
            if version is not None and version != actual_version:
                raise KernelFault("STALE_REFERENCE", "映射资源版本已改变")
            try:
                fcntl(fd, _F_ADD_SEALS, _FREEZE)
            except OSError as exc:
                if exc.errno == errno.EBUSY:
                    raise KernelFault("MAPPING_UNAVAILABLE", "Provider 未释放可写视图") from exc
                raise
            grant.offer.close()
            grant.offer = Offer()
            grant.expiry.cancel()
            grant.expiry = loop.call_at(
                min(deadline, loop.time() + DELIVERY_SECONDS), self.expire, key, grant
            )
            prepared = True
            receipt = {"data_offer": grant.offer.metadata(), "length": length, "eof": eof}
            if mode is not None:
                receipt.update(reference=reference, version=actual_version)
            return receipt
        except OSError as exc:
            raise self.host_fault("准备", exc) from exc
        finally:
            if not prepared:
                self.close(key)
            obj.pins -= 1
            await self.kernel._release(obj)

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

        def prepare(_):
            self.check(grant)
            grant.offer.arm(grant.fd, grant.domain.process.pid, lambda: self.check(grant))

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
                },
                payload,
                prepare=prepare,
                reply_timeout=2 if grant.mode is None else self.budget.produce_seconds,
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
            request.meta.get("op") != "map"
            or reply.error is not None
            or "data_offer" not in reply.meta
        ):
            return reply
        self.kernel._target(session, request.meta["handle"])
        key = (session.session_id, request.req_id)
        grant = self.pending.get(key)
        if grant is None:
            raise KernelFault("MAPPING_UNAVAILABLE", "映射领取已结束")
        self.check(grant)
        pid = (
            self.kernel.processes.get(session.domain_id).process.pid if session.domain_id else None
        )
        grant.offer.arm(
            grant.fd, pid, lambda: self.check(grant), lambda: self.mark_delivered(grant)
        ).add_done_callback(lambda task: self.delivered(key, task))
        return reply

    def mark_delivered(self, grant):
        grant.delivered = True
        self.budget.reservations[grant.reference].delivered = True

    def delivered(self, key, task):
        if not task.cancelled():
            task.exception()
        self.close(key)

    def aclose(self):
        for key in list(self.pending):
            self.close(key)
        self.budget.wake()
