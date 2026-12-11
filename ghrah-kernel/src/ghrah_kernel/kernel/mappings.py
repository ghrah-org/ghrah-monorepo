# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""从 Scheme 许可派生一次性的宿主共享映射交付。"""

import asyncio
import os
import secrets
import socket
import sys
from contextlib import suppress
from dataclasses import dataclass

from ..context import ProviderContext
from ..mapping import DELIVERY_SECONDS, MAX_MAPPING_BYTES, offer_descriptor
from .tables import Domain, Handle, KernelFault, Session

MAX_PENDING_MAPPINGS = 16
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

    def arm(self, fd, pid, authorize):
        self.task = asyncio.create_task(
            offer_descriptor(self.socket, self.token, fd, pid, authorize)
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
    offer: Offer | None = None
    production: asyncio.Task | None = None
    expiry: asyncio.TimerHandle | None = None
    fault: KernelFault | None = None


class Mappings:
    def __init__(self, kernel):
        self.kernel = kernel
        self.pending: dict[tuple[str, int], Grant] = {}

    def check(self, grant):
        if grant.fault is not None:
            raise grant.fault
        if self.kernel.shutdown.active or self.kernel._closing:
            raise KernelFault("SHUTTING_DOWN", "内核已关闭映射接纳")
        self.kernel.source_live(grant.session, grant.source)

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

    def expire(self, key, grant):
        try:
            self.check(grant)
        except KernelFault as exc:
            self.close(key, exc)
        else:
            self.close(key)

    def invalidate(self):
        for key, grant in list(self.pending.items()):
            try:
                self.check(grant)
            except KernelFault as exc:
                self.close(key, exc)

    async def create(self, session, request):
        if sys.platform != "linux":
            raise KernelFault("NOT_SUPPORTED", "共享映射目前支持 Linux")
        from fcntl import fcntl

        meta = request.meta
        source, obj, scheme = self.kernel._target(session, meta["handle"])
        action, capacity, offset = meta["action"], meta["capacity"], meta.get("offset", 0)
        if not isinstance(action, str) or action not in source.actions:
            raise KernelFault("ACCESS_DENIED", "句柄不允许该映射动作")
        if scheme.domain_id is None:
            raise KernelFault("NOT_SUPPORTED", "内建方案不支持映射")
        if (
            type(capacity) is not int
            or not 1 <= capacity <= MAX_MAPPING_BYTES
            or type(offset) is not int
            or offset < 0
        ):
            raise KernelFault("INVALID_ARGUMENT", "映射窗口大小或偏移无效")
        if len(self.pending) >= MAX_PENDING_MAPPINGS:
            raise KernelFault("QUOTA_EXCEEDED", "待交付映射额度已满")
        domain = self.kernel.processes.get(scheme.domain_id)
        fd = os.memfd_create("ghrah-map", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        grant = Grant(self.kernel.new_id("mapping"), session, source, domain, fd)
        key = (session.session_id, request.req_id)
        self.pending[key] = grant
        loop = asyncio.get_running_loop()
        obj.pins += 1
        prepared = False
        try:
            os.ftruncate(fd, capacity)
            fcntl(fd, _F_ADD_SEALS, _FIXED_SIZE)
            grant.offer = Offer()
            grant.expiry = loop.call_at(source.expiry, self.expire, key, grant)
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
            try:
                fcntl(fd, _F_ADD_SEALS, _FREEZE)
            except OSError as exc:
                raise KernelFault("MAPPING_UNAVAILABLE", "Provider 未释放可写视图") from exc
            grant.offer.close()
            grant.offer = Offer()
            grant.expiry.cancel()
            grant.expiry = loop.call_at(
                min(source.expiry, loop.time() + DELIVERY_SECONDS), self.expire, key, grant
            )
            prepared = True
            return {"data_offer": grant.offer.metadata(), "length": length, "eof": eof}
        finally:
            if not prepared:
                self.close(key)
            obj.pins -= 1
            await self.kernel._release(obj)

    async def produce(self, grant, scheme_id, provider_object, action, capacity, offset, payload):
        context = ProviderContext(
            grant.session.principal,
            grant.session.session_id,
            grant.session.domain_id,
            grant.session.resolution_scope,
            scheme_id,
            provider_object,
            grant.reference,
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
        if request.meta.get("op") != "map" or reply.error is not None:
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
        grant.offer.arm(grant.fd, pid, lambda: self.check(grant)).add_done_callback(
            lambda task: self.delivered(key, task)
        )
        return reply

    def delivered(self, key, task):
        if not task.cancelled():
            task.exception()
        self.close(key)

    def aclose(self):
        for key in list(self.pending):
            self.close(key)
