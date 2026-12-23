# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""由 Kernel 核准单次普通调用的写端、冻结点和只读目标。"""

import asyncio
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

from ..rpc_payload import MAX_SEQUENCE, REFERENCE, REQUESTS, VERSION
from .mapping_policy import Admission
from .mapping_settlement import Holding
from .rpc_payload import active
from .tables import Invocation, KernelFault, Session

if TYPE_CHECKING:
    from .runtime import Kernel


@dataclass(slots=True)
class Upload:
    admission: Admission
    domain_id: str
    ref: dict
    fd: int
    lease: object
    offer: object
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    wrote: bool = False
    delivered: bool = False
    closed: bool = False
    expiry: asyncio.TimerHandle | None = None


class Requests:
    """预算与共享映射共用。Kernel 不映射、不拼接、不解码正文。"""

    def __init__(self, kernel: Kernel):
        self.kernel = kernel
        self.pending: dict[str, Invocation] = {}
        self.created = 0

    def check(self, call: Invocation) -> None:
        """提交和两次宿主交接前检查原会话、安装代、权限与精确实例。"""
        upload = call.upload
        if (
            upload.closed
            or call.stop_reason
            or (not call.observed and not upload.ready.is_set())
            or not call.owner.active
        ):
            raise KernelFault(call.stop_reason or "STALE_REFERENCE", "请求预留已失效")
        if self.kernel.shutdown.active or self.kernel._closing:
            raise KernelFault("SHUTDOWN", "内核已停止接纳调用")
        if call.deadline is not None and call.deadline <= asyncio.get_running_loop().time():
            raise KernelFault("TIMED_OUT", "请求截止时间已到")
        self.kernel.mappings.policy.check(upload.admission)
        if not active(self.kernel, call.owner):
            raise KernelFault("MAPPING_ADMISSION_CLOSED", "请求映射已停用")
        source = self.kernel.references.nodes[call.source]
        self.kernel.references.check(source)
        if not upload.ready.is_set():
            self.kernel.source_live(call.owner, source)
        domain = self.kernel.processes.get(upload.domain_id)
        if domain.reaped or domain.state not in ("ready", "draining"):
            raise KernelFault("STALE_REFERENCE", "请求目标已退出")

    async def reserve(self, session: Session, request) -> dict:
        """先取得有界额度，再登记原调用。写入期间不持有对象执行锁。"""
        meta = request.meta
        if self.kernel.shutdown.active or self.kernel._closing:
            raise KernelFault("SHUTDOWN", "已关闭请求预留")
        handle, _, scheme = self.kernel._target(session, meta["handle"])
        action = meta["action"]
        if not isinstance(action, str) or action not in handle.actions:
            raise KernelFault("ACCESS_DENIED", "句柄未授权此动作")
        selected = active(self.kernel, session)
        if (
            not selected
            or "request" not in selected["mapped_directions"]
            or not scheme.request_mapping
            or "request" not in scheme.payload_actions.get(action, ())
        ):
            raise KernelFault("NOT_SUPPORTED", "未协商请求映射")
        if selected["admission_generation"] != meta["admission_generation"]:
            raise KernelFault("STALE_REFERENCE", "请求安装代无效")
        mappings = self.kernel.mappings
        admission = mappings.policy.start()
        domain = self.kernel.processes.get(scheme.domain_id)
        size, digest = meta["length"], meta["sha256"]
        if (
            type(size) is not int
            or size <= 0
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
        ):
            raise KernelFault("INVALID_ARGUMENT", "请求大小或摘要无效")
        if size > mappings.budget.snapshot:
            raise KernelFault("MAPPING_QUOTA_EXCEEDED", "请求超出快照额度")
        deadline = meta["deadline"]
        now = asyncio.get_running_loop().time()
        expires = now + mappings.budget.establish_ms / 1000
        if deadline is not None:
            if not (
                type(deadline) is float
                and math.isfinite(deadline)
                or type(deadline) is int
                and -MAX_SEQUENCE - 1 <= deadline <= MAX_SEQUENCE
            ):
                raise KernelFault("INVALID_ARGUMENT", "请求截止时间无效")
            expires = min(expires, deadline)
        token = uuid4().hex + ":" + digest
        ref = {
            "version": VERSION,
            "direction": "request",
            "reference": token,
            "length": size,
            "admission_generation": admission.identifier,
        }
        await mappings.budget.reserve(
            (session.session_id, request.req_id),
            token,
            domain.domain_id,
            size,
            generation=admission.identifier,
            producer=session.domain_id,
            wait=False,
            deadline=expires,
            authorize=lambda: self.kernel.source_live(session, handle),
        )
        mappings.budget.reservations[token].request = True
        fd = lease = offer = None
        try:
            fd = mappings.host.allocate(size)
            lease = mappings.host.Lease(fd)
            offer = mappings.host.Offer()
            upload = Upload(admission, domain.domain_id, ref, fd, lease, offer)
            result = self.kernel.calls.invoke(session, request, upload=upload)
        except BaseException as exc:
            if offer is not None:
                offer.close()
            if lease is not None:
                lease.close()
            if fd is not None:
                mappings.host.close_handle(fd)
            mappings.budget.release(token)
            if isinstance(exc, OSError):
                raise mappings.host_fault("请求暂存", exc) from exc
            raise
        key = result["invocation_id"]
        call = self.kernel.invocations[key]
        self.pending[key] = call
        self.created += 1
        mappings.settlement.holdings[token] = Holding(lease, None)
        upload.expiry = asyncio.get_running_loop().call_at(expires, self._expire, call)
        return {
            **result,
            "reference": token,
            "window_bytes": mappings.budget.window,
            "data_offer": offer.metadata(),
        }

    def _expire(self, call):
        if not call.upload.ready.is_set():
            self.kernel.calls.interrupt(call, "TIMED_OUT")
            call.observed = False
            if call.task.done():
                self.kernel.calls.remove_record(call.invocation_id)

    def arm(self, call: Invocation, *, write: bool) -> None:
        """控制回执取得发送位置后才允许原进程领走一次描述符。"""
        self.check(call)
        upload = call.upload
        domain = self.kernel.processes.get(call.owner.domain_id if write else upload.domain_id)

        def delivered():
            upload.lease.stop_sending()
            if write:
                upload.wrote = True
            else:
                upload.delivered = True
                self.kernel.mappings.budget.reservations[upload.ref["reference"]].delivered = True

        def done(task):
            if not task.cancelled():
                task.exception()

        try:
            fd = upload.lease.prepare(write=write)
            task = upload.offer.arm(
                fd, domain.process, lambda: self.check(call), delivered, write=write
            )
            task.add_done_callback(done)
        except OSError as exc:
            raise self.kernel.mappings.host_fault("请求交接", exc) from exc

    async def commit(self, session: Session, meta: dict) -> dict:
        """同一提交仅解除一次等待。查询与重发确认均不重新执行。"""
        if not isinstance(meta["invocation"], str):
            raise KernelFault("INVALID_ARGUMENT", "调用标识无效")
        call = self.kernel.calls.owned(session, meta["invocation"])
        upload = call.upload
        if not upload or upload.ref["reference"] != meta["reference"]:
            raise KernelFault("STALE_REFERENCE", "请求版本无效")
        if meta["operation"] == "rpc_commit" and not upload.ready.is_set():
            self.check(call)
            if not upload.wrote or not upload.lease.released():
                raise KernelFault("MAPPING_WINDOW_BUSY", "写端尚未归还")
            mappings = self.kernel.mappings
            try:
                await mappings.host.freeze(upload.fd, upload.ref["length"])
                upload.offer.close()
                upload.offer = mappings.host.Offer()
            except OSError as exc:
                raise mappings.host_fault("请求冻结", exc) from exc
            upload.expiry.cancel()
            mappings.budget.reservations[meta["reference"]].producing = False
            mappings.budget.wake()
            upload.ready.set()
        return {
            "invocation_id": call.invocation_id,
            "committed": upload.ready.is_set(),
            "dispatch_fact": "DISPATCHED" if call.dispatched else "NOT_DISPATCHED",
        }

    def attach(self, call: Invocation, meta: dict) -> None:
        """仅向派发选中的 Provider 附加独立的只读交接信息。"""
        self.check(call)
        upload = call.upload
        meta[REFERENCE] = upload.ref
        meta[REQUESTS] = {
            "admission_generation": upload.admission.identifier,
            "data_offer": upload.offer.metadata(),
            "window_bytes": self.kernel.mappings.budget.window,
        }

    def returned(self, domain: str, meta: dict) -> None:
        """只接收实际目标实例发来的归还。宿主解除仍须独立确认。"""
        call = self.pending.get(meta.get("invocation_id"))
        if (
            call
            and call.upload.domain_id == domain
            and call.upload.delivered
            and meta.get("reference") == call.upload.ref["reference"]
        ):
            held = self.kernel.mappings.budget.reservations[meta["reference"]]
            held.returned = held.claimed = True
            self.close(call)

    def close(self, call: Invocation) -> None:
        """关闭交接入口，持有中的宿主租约继续占额。"""
        upload = call.upload
        if not upload or upload.closed:
            return
        self.pending.pop(call.invocation_id, None)
        upload.closed = True
        if not call.observed:
            upload.expiry.cancel()
        upload.offer.close()
        mappings = self.kernel.mappings
        mappings.host.close_handle(upload.fd)
        mappings.settlement.close(upload.ref["reference"], "request_closed")

    def prune(self) -> None:
        """撤权、失联或停用后停止尚未交接的请求。"""
        for call in list(self.pending.values()):
            try:
                self.check(call)
            except KernelFault as exc:
                if not call.dispatched:
                    self.kernel.calls.interrupt(call, exc.code)
                self.close(call)
