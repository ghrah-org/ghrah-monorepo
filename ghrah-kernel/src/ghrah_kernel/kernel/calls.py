# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""异步调用、有限结算、在途持有与交付资格；不解释业务载荷。"""

import asyncio
import math
from dataclasses import asdict, replace

from ..protocol import Envelope, ErrorRecord, encode_envelope
from ..rpc_payload import MAX_SEQUENCE, REFERENCE, RESULT_FAULT, RPC_PAYLOAD, reference_error
from ..wire import MessageTooLarge
from .builtin_contract import Rejected
from .builtins import invoke_builtin
from .dependency import Dependencies
from .rpc_payload import STOP_MESSAGE, active, dispatch_meta
from .rpc_requests import Requests
from .rpc_results import Results
from .tables import Invocation, KernelFault


def encode_wait(reply: Envelope, max_bytes: int) -> bytes:
    """按最终信封计量，只缩减本次交付，不改动调用记录或下次等待。"""
    data = encode_envelope(reply)
    if len(data) <= max_bytes:
        return data

    meta = reply.meta.copy()
    meta.pop(REFERENCE, None)
    if meta["delivery_status"] == "DELIVERED":
        meta["delivery_status"] = "MESSAGE_TOO_LARGE"
    compact = replace(reply, meta=meta, opaque_payload=None)
    data = encode_envelope(compact)
    if len(data) <= max_bytes:
        return data
    # Provider 的错误文本或错误码本身也可能占满原帧。
    if error := meta["call_error"]:
        for code in (error["code"], "MESSAGE_TOO_LARGE"):
            meta["call_error"] = {"code": code, "message": "错误详情超出消息上限"}
            data = encode_envelope(compact)
            if len(data) <= max_bytes:
                return data

    # 极小端点或异常长的请求编号可能连最小结算记录也容纳不下。
    data = encode_envelope(reply.failure("MESSAGE_TOO_LARGE", "等待回执超出消息上限"))
    if len(data) > max_bytes:
        raise MessageTooLarge("端点无法容纳等待错误回执")
    return data


class Calls:
    settlement_seconds = 0.05

    def __init__(self, kernel):
        self.kernel = kernel
        self.dependencies = Dependencies(kernel)
        self.late_replies = 0
        self.results = Results(kernel)
        self.requests = Requests(kernel)

    def unobserve(self, invocation: Invocation) -> None:
        """关闭尚未提交的暂存。已经提交的调用继续按执行事实结算。"""
        invocation.observed = False
        if invocation.upload and not invocation.upload.ready.is_set():
            self.interrupt(invocation, "CANCELLED")
            invocation.upload.expiry.cancel()
        if invocation.task.done():
            self.remove_record(invocation.invocation_id)

    def remove_record(self, reference: str) -> None:
        """仅在调用记录实际移除时释放会话名额，允许收尾路径重复清理。"""
        invocation = self.kernel.invocations.pop(reference, None)
        if invocation is not None:
            self.results.drop(invocation)
            invocation.owner.invocation_records -= 1
            self.kernel.processes.schedule_collection()

    def invoke(self, session, request, *, upload=None):
        meta = request.meta
        handle, obj, scheme = self.kernel._target(session, meta["handle"])
        if meta["action"] not in handle.actions:
            raise KernelFault("ACCESS_DENIED", "句柄不允许该动作")
        if code := reference_error(request, "request"):
            raise KernelFault(code, "请求正文引用无效或未协商")
        if RPC_PAYLOAD in meta:
            raise KernelFault("INVALID_ARGUMENT", "调用方不能指定下游预算")
        deadline = meta.get("deadline")
        if (
            RPC_PAYLOAD in session.hello
            and type(deadline) is int
            and not -MAX_SEQUENCE - 1 <= deadline <= MAX_SEQUENCE
        ):
            raise KernelFault("INVALID_ARGUMENT", "已协商的截止时间超出 CBOR 基本整数范围")
        if deadline is not None and (
            type(deadline) not in (int, float) or not math.isfinite(deadline)
        ):
            raise KernelFault("INVALID_ARGUMENT", "deadline 必须为有限单调时钟值")
        if session.invocation_records >= 64:
            raise KernelFault("QUOTA_EXCEEDED", "调用观察记录已满")
        invocation = Invocation(
            self.kernel.new_id("invocation"),
            session,
            obj.object_id,
            meta["action"],
            request.opaque_payload,
            source=handle.handle_id,
            upload=upload,
            deadline=deadline,
        )
        parent = self.dependencies.check(session, meta, invocation)
        if deadline is not None and scheme.domain_id is not None:
            if len(self.kernel.policy_requests) >= 64:
                raise KernelFault("QUOTA_EXCEEDED", "超时策略事实预留已满")
            domain = self.kernel.processes.get(scheme.domain_id)
            self.kernel.policy_requests[invocation.invocation_id] = {
                "invocation_id": invocation.invocation_id,
                "domain_id": domain.domain_id,
                "status": "reserved",
            }
        if parent:
            parent.waiting_for = (invocation.invocation_id, False)
        obj.pins += 1
        # 与记录一同登记，等待取回结果和调用结算不改变配额。
        self.kernel.invocations[invocation.invocation_id] = invocation
        session.invocation_records += 1
        invocation.task = asyncio.create_task(self.run(invocation, obj, scheme))
        return {"invocation_id": invocation.invocation_id}

    def owned(self, session, reference):
        invocation = self.kernel.invocations.get(reference)
        if invocation is None or invocation.owner is not session or not invocation.observed:
            raise KernelFault("INVALID_INVOCATION", "调用不属于当前会话")
        return invocation

    def interrupt(self, invocation, reason):
        if invocation.terminal.is_set():
            return False
        # 首个执行停止原因固定；后续撤权依然会阻止结果交付。
        if invocation.stop_reason is None:
            invocation.stop_reason = reason
            invocation.policy_action_required = reason == "TIMED_OUT" and invocation.dispatched
            invocation.interrupted.set()
        return True

    def acknowledge_policy(self, arguments):
        reference = arguments["invocation_id"]
        record = self.kernel.policy_requests.get(reference) or next(
            (x for x in self.kernel.policy_decisions if x["invocation_id"] == reference), None
        )
        if record is None or record["status"] == "reserved":
            raise KernelFault("NOT_FOUND", "没有该待处理超时事实")
        if arguments["domain_id"] != record["domain_id"]:
            raise KernelFault("STALE_REFERENCE", "策略回执的精确实例不匹配")
        decision = arguments["decision"]
        if record["status"] == "acked":
            if record["decision"] != decision:
                raise KernelFault("REGISTRATION_CONFLICT", "同一策略事实的回执不同")
            return record
        result = {**record, "status": "acked", "decision": decision}
        self.kernel.policy_requests.pop(reference)
        self.kernel.policy_decisions.append(result)
        return result

    def commit(self, invocation, request):
        if self.kernel.shutdown.active:
            raise KernelFault("SHUTDOWN", "停机后不再提交排队工作")
        handle = self.kernel.references.nodes[invocation.source]
        self.kernel.references.check(handle)
        scheme = self.kernel.schemes[handle.basis[0]]
        if (
            request is not None
            and RPC_PAYLOAD in request.meta
            and not active(self.kernel, invocation.owner)
        ):
            raise KernelFault("STALE_REFERENCE", "派发前正文协商代次已失效")
        if scheme.domain_id is not None:
            domain = self.kernel.processes.get(scheme.domain_id)
            if domain.reaped or domain.state not in ("ready", "draining"):
                raise KernelFault("STALE_REFERENCE", "传输提交前实例已终结")
        if invocation.stop_reason:
            raise KernelFault(invocation.stop_reason, "派发前调用已停止")
        if (
            invocation.deadline is not None
            and invocation.deadline <= asyncio.get_running_loop().time()
        ):
            self.interrupt(invocation, "TIMED_OUT")
            raise KernelFault("TIMED_OUT", "派发前截止时间已到")
        if invocation.upload:
            self.requests.arm(invocation, write=False)
        invocation.dispatched, invocation.effect, invocation.state = True, "UNKNOWN", "DISPATCHED"
        return request

    async def execute(self, invocation, obj, scheme):
        try:
            if invocation.upload:
                await invocation.upload.ready.wait()
            async with obj.invoke_lock:
                if scheme.domain_id is None:
                    self.commit(invocation, None)
                    try:
                        payload, effect = await invoke_builtin(
                            self.kernel,
                            invocation.owner,
                            scheme.name,
                            invocation.action,
                            invocation.payload,
                            self.kernel.references.nodes[invocation.source],
                        )
                    except Rejected as exc:
                        return None, ErrorRecord(exc.code, str(exc)), "PROVIDER_REPORTED_NO_EFFECT"
                    return payload, None, effect
                domain = self.kernel.processes.get(scheme.domain_id)
                if domain.state not in ("ready", "draining") or domain.reaped:
                    raise KernelFault("STALE_REFERENCE", "派发前实例终结")
                sent = dispatch_meta(self.kernel, invocation, obj, scheme, domain)
                if invocation.upload:
                    self.requests.attach(invocation, sent)
                reply = await self.kernel._rpc(
                    domain,
                    sent,
                    invocation.payload,
                    prepare=lambda request: self.commit(invocation, request),
                    reply_timeout=None,
                )
                effect = {
                    "NO_EFFECT": "PROVIDER_REPORTED_NO_EFFECT",
                    "EFFECT_OCCURRED": "PROVIDER_REPORTED_EFFECT",
                }.get(reply.meta.get("reported_effect"), "UNKNOWN")
                if (REFERENCE in reply.meta or RESULT_FAULT in reply.meta) and (
                    code := self.results.accept(invocation, domain, obj, sent, reply)
                ):
                    return None, ErrorRecord(code, "结果正文引用无效或未协商"), effect
                return reply.opaque_payload, reply.error, effect
        except KernelFault as exc:
            return (
                None,
                ErrorRecord(exc.code, str(exc)),
                "UNKNOWN" if invocation.dispatched else "NOT_DISPATCHED",
            )
        except Exception as exc:
            self.kernel.errors.append(repr(exc))
            return (
                None,
                ErrorRecord("INTERNAL_ERROR", repr(exc)),
                "UNKNOWN" if invocation.dispatched else "NOT_DISPATCHED",
            )

    async def notify_cancel(self, invocation, scheme, worker):
        if scheme.domain_id is None:
            return
        domain = self.kernel.processes.get(scheme.domain_id)
        if domain.reaped:
            return
        try:
            # 取消回执不作为效果证据；只有原调用答复能够报告效果。
            await domain.peer.cancel_invocation(scheme.scheme_id, invocation.invocation_id, worker)
        except ConnectionError, OSError, TimeoutError:
            pass

    async def run(self, invocation, obj, scheme):
        loop = asyncio.get_running_loop()
        timers = []
        worker = asyncio.create_task(self.execute(invocation, obj, scheme))
        interrupted = asyncio.create_task(invocation.interrupted.wait())
        source = self.kernel.references.nodes[invocation.source]
        if invocation.deadline is not None:
            timers.append(
                loop.call_at(invocation.deadline, self.interrupt, invocation, "TIMED_OUT")
            )
        if math.isfinite(source.expiry):
            timers.append(loop.call_at(source.expiry, self.interrupt, invocation, "REVOKED"))
        try:
            await asyncio.wait((worker, interrupted), return_when=asyncio.FIRST_COMPLETED)
            if invocation.stop_reason is not None:
                if not invocation.dispatched:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                    invocation.result, invocation.error, invocation.effect = (
                        None,
                        ErrorRecord(invocation.stop_reason, "调用在派发前停止"),
                        "NOT_DISPATCHED",
                    )
                else:
                    invocation.state = "SETTLING"
                    self.kernel.maintain(self.notify_cancel(invocation, scheme, worker))
                    try:
                        payload, error, effect = await asyncio.wait_for(
                            asyncio.shield(worker), self.settlement_seconds
                        )
                    except TimeoutError:
                        payload, _error, effect = None, None, "UNKNOWN"
                    invocation.result, invocation.effect = payload, effect
                    invocation.error = ErrorRecord(invocation.stop_reason, STOP_MESSAGE)
                if invocation.cycle:
                    invocation.error = ErrorRecord("WAIT_CYCLE", "同步等待成环，已撤回未派发调用")
                self.results.drop(invocation)
                invocation.state = invocation.stop_reason
            else:
                invocation.result, invocation.error, invocation.effect = worker.result()
                invocation.state = "FAILED" if invocation.error else "COMPLETED"
            invocation.terminal.set()
            policy = self.kernel.policy_requests.get(invocation.invocation_id)
            if policy is not None:
                if invocation.policy_action_required:
                    policy.update({**self.facts(invocation)[0], "status": "pending"})
                    self.kernel.notify_supervision({"type": "policy_action_required", **policy})
                else:
                    self.kernel.policy_requests.pop(invocation.invocation_id)
            self.kernel.changed.set()
            # 观察终结不等于 Provider 已停止。仍持有对象，直到原答复或端点终结。
            if not worker.done():
                await worker
                self.late_replies += 1
        finally:
            if invocation.upload:
                self.requests.close(invocation)
            for timer in timers:
                timer.cancel()
            interrupted.cancel()
            await asyncio.gather(interrupted, return_exceptions=True)
            obj.pins -= 1
            await self.kernel._release(obj)
            if not invocation.observed or not invocation.owner.active:
                self.remove_record(invocation.invocation_id)
            self.kernel.processes.schedule_collection()
            self.kernel.changed.set()

    async def wait(self, session, meta):
        invocation = self.owned(session, meta["invocation"])
        timeout = self.timeout(meta)
        parent = (
            self.dependencies.check(session, meta, invocation, admitted=True) if timeout else None
        )
        if parent:
            parent.waiting_for = (invocation.invocation_id, True)
        try:
            await asyncio.wait_for(invocation.terminal.wait(), timeout=timeout)
        except TimeoutError:
            raise KernelFault("WAIT_TIMEOUT", "仅等待超时，调用未被取消") from None
        finally:
            if parent and parent.waiting_for == (invocation.invocation_id, True):
                parent.waiting_for = None
        return self.facts(invocation)

    @staticmethod
    def facts(invocation):
        return {
            "invocation_id": invocation.invocation_id,
            "settlement_state": invocation.state,
            "dispatch_fact": "DISPATCHED" if invocation.dispatched else "NOT_DISPATCHED",
            "effect_evidence": invocation.effect,
            "call_error": asdict(invocation.error) if invocation.error else None,
            "policy_action_required": invocation.policy_action_required,
        }, invocation.result

    @staticmethod
    def timeout(meta):
        timeout = meta.get("timeout_ms", 2000)
        if type(timeout) is not int or not 0 <= timeout <= 3000:
            raise KernelFault("INVALID_ARGUMENT", "等待预算范围为 0..3000 ms")
        return timeout / 1000

    def delivery(self, session, request, reply):
        reference = request.meta.get("invocation") or (
            reply.meta.get("target", {}).get("reference")
            if reply.meta.get("target", {}).get("kind") == "invocation"
            else None
        )
        if request.meta.get("op") != "wait" or reference is None or reply.error:
            return reply
        invocation = self.owned(session, reference)
        try:
            handle = self.kernel.references.nodes[invocation.source]
            self.kernel.references.check(handle)
            scheme = self.kernel.schemes[handle.basis[0]] if handle.basis else None
            if scheme and scheme.domain_id is not None:
                domain = self.kernel.processes.get(scheme.domain_id)
                if domain.reaped or domain.state not in ("ready", "draining"):
                    raise KernelFault("STALE_REFERENCE", "结果目标实例已终结")
            status = invocation.result_fault or "DELIVERED"
            if invocation.frozen is not None:
                frozen = self.results.resolve(session, reference)
                reply = replace(reply, meta={**reply.meta, REFERENCE: frozen.ref})
        except KernelFault as exc:
            status = exc.code
        return replace(
            reply,
            meta={**reply.meta, "delivery_status": status},
            opaque_payload=reply.opaque_payload if status == "DELIVERED" else None,
        )
