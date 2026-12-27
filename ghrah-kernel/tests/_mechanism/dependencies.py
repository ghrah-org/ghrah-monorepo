# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受管服务之间的同步回调、对象别名、排队和经内核订阅续办的实例。"""

import asyncio
import time
from pathlib import Path

from ghrah_kernel.client import InvokeRejectedError, RemoteError
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.protocol import Envelope, encode_envelope
from ghrah_kernel.provider import Provider, ProviderResult
from ghrah_kernel.worker import connect_worker

from .contracts import SERVICE_SCHEMES
from .liveness import barrier

PATH = "/scheme/ability/main"
AGENT = "/scheme/agent/demo"


class WithEvents(Provider):
    """为实例提供单一事件订阅。把授权代次绑定到本次订阅的游标。"""

    subscription = None
    sequence = 0

    async def _dispatch(self, request):
        meta = request.meta
        if meta["op"] == "subscribe":
            epoch = ":".join(map(str, meta["basis"])) + ":" + meta["authorization_epoch"]
            self.subscription = dict(
                tag=meta["tag"],
                scheme_id=meta["scheme_id"],
                epoch=epoch,
                provider_object_id="subscription",
            )
            return dict(provider_object_id="subscription", epoch=epoch, start_seq=1), None
        return await super()._dispatch(request)

    async def emit(self, ticket: str) -> None:
        """完整走内核事件路由，不用进程间文件传输续办请求。"""
        self.sequence += 1
        event = Envelope(
            "event",
            self.sequence,
            dict(self.subscription, seq=self.sequence),
            encode_payload(ticket),
        )
        await self.endpoint.send(encode_envelope(event))


async def serve() -> None:
    """用同一实例的两个独立打开和一个副本区分可执行路径。"""
    async with (
        connect_worker(accept_shared_mapping=True, rpc_payload_directions=("request",)) as worker,
        asyncio.TaskGroup() as tasks,
    ):
        root = Path(worker.configuration["root"])
        kind = worker.configuration["kind"]
        schemes = SERVICE_SCHEMES[kind]
        c = worker.caller
        x = alias = other = agent = queued = None
        writes = 0
        saved = None
        event_result = None
        revision = 0
        intent = None
        last_ticket = None

        def opened(ctx, path):
            return dict(
                result="opened",
                provider_object_id=path or "/",
                actions=schemes[0]["actions"],
                grant=dict(
                    principal=ctx.principal,
                    grant_id="test",
                    revision=1,
                    expiry=time.monotonic() + 90,
                    allowed_actions=schemes[0]["actions"],
                    transfer_policy={"kind": "none"},
                    depth_left=0,
                ),
            )

        async def resume(ticket, subscription, epoch, deadline):
            nonlocal event_result
            try:
                item = await c.wait_item(subscription)
                if item["event"]["terminal"]:
                    event_result = item["event"]["status"]
                    return
                if item["value"] != ticket or item["event"]["cursor"]["epoch"] != epoch:
                    event_result = "STALE_EVENT"
                    return
                if deadline <= time.monotonic():
                    event_result = "EXPIRED"
                    return
                ref = await c.invoke(x, "echo", ["resume", ticket], deadline=deadline)
                try:
                    result = await c.wait(ref)
                    event_result = result.error.code if result.error else result.value
                finally:
                    await c.close(ref)
            except RemoteError as exc:
                event_result = exc.code
            finally:
                await c.close(subscription)
                (root / "resumed").touch()

        async def run(ctx, arg):
            nonlocal x, alias, other, agent, queued, writes, saved, intent, revision, last_ticket
            if arg == "prepare":
                assert c.session["rpc_dependency_v1"]
                x = await c.open(PATH, actions=["echo", "events"])
                if kind == "ability":
                    alias = (await c.dup(x))["handle_id"]
                    other = await c.open(PATH, actions=["echo"])
                    agent = await c.open(AGENT, actions=["run"])
                return "ok"
            if kind == "agent":
                if isinstance(arg, dict) and "foreign" in arg:
                    reply = await c.rpc.exchange(
                        dict(op="invoke", handle=x, action="echo", sync_parent=arg["foreign"]),
                        encode_payload("write"),
                    )
                    return reply.error.code
                return await c.call(x, "echo", "bounce")
            if arg in ("large_alias", "large_independent"):
                return await c.call(alias if arg == "large_alias" else other, "echo", "L" * 70000)
            if arg == "write" or (isinstance(arg, str) and len(arg) == 70000):
                writes += 1
                return writes
            if arg == "probe":
                return [writes, event_result]
            if arg in ("race", "last"):
                (root / ctx.invocation_id).touch()
                await barrier(root / ("last" if arg == "last" else "go"))
                return await c.call(other, "echo", "write")
            if arg == "indirect":
                ref = await c.invoke(other, "echo", "waiting")
                try:
                    await barrier(root / "link")
                    return (await c.wait(ref)).value
                finally:
                    await c.close(ref)
            if arg == "waiting":
                try:
                    return await c.call(alias, "echo", "write")
                except RemoteError as exc:
                    r = exc.receipt
                    return [
                        r.invocation_id,
                        r.settlement_state,
                        r.dispatch_fact,
                        r.effect_evidence,
                        exc.code,
                    ]
            if arg == "blocked":
                await barrier(root / "release")
                return "done"
            if arg == "duplicate":
                ref = await c.invoke(other, "echo", "blocked")
                try:
                    first = tasks.create_task(
                        c._request("wait", invocation=ref, sync_parent=ctx.invocation_id)
                    )
                    await barrier(root / "duplicate")
                    try:
                        await c.wait(ref, timeout_ms=100)
                    except RemoteError as exc:
                        assert exc.code == "DEPENDENCY_BUSY"
                    else:
                        raise AssertionError("同一处理器不能重复声明等待")
                    (root / "checked").touch()
                    return (await first).meta["settlement_state"]
                finally:
                    await c.close(ref)
            if arg == "timeout":
                ref = await c.invoke(other, "echo", "blocked")
                try:
                    try:
                        await c.wait(ref, timeout_ms=25)
                    except RemoteError as exc:
                        assert exc.code == "WAIT_TIMEOUT"
                    else:
                        raise AssertionError("等待应超时")
                    # 未结束的旧调用不能占用旧等待关系。
                    assert await c.call(x, "echo", "write") == 1
                    (root / "release").touch()
                    return (await c.wait(ref)).value
                finally:
                    await c.close(ref)
            if arg == "bounce":
                return await c.call(alias, "echo", "write")
            if arg == "save":
                saved = ctx.invocation_id
                return "ok"
            if arg == "stale":
                reply = await c.rpc.exchange(
                    dict(op="invoke", handle=x, action="echo", sync_parent=saved),
                    encode_payload("write"),
                )
                return reply.error.code
            if arg == "foreign":
                return await c.call(agent, "run", {"foreign": ctx.invocation_id})
            if arg == "flush":
                return await c.call(x, "echo", "probe")
            if arg == "collect":
                result = await c.wait(queued)
                await c.close(queued)
                return result.value
            if arg == "advance":
                revision += 1
                return "ok"
            if arg == "revoke":
                await c.revoke({"type": "handle", "handle": x})
                return "ok"
            if arg == "fire":
                await provider.emit(intent[0])
                await provider.emit(last_ticket)
                return "ok"
            if isinstance(arg, list):
                action, token = arg
                who = (ctx.principal, ctx.session_id, ctx.scheme_id, ctx.provider_object_id)
                if action == "begin":
                    last_ticket = ctx.invocation_id
                    intent = (last_ticket, who, revision, ctx.deadline)
                    return ["pending", intent[0]]
                if action == "resume":
                    if not intent or token != intent[0]:
                        return "DUPLICATE"
                    if who != intent[1]:
                        return "WRONG_OWNER"
                    if revision != intent[2] or time.monotonic() >= intent[3]:
                        return "STALE"
                    intent = None
                    writes += 1
                    return "applied"
            if arg in ("event", "expired"):
                sub = await c._request("subscribe", handle=x, topic="events", cursor=None)
                deadline = time.monotonic() + (0.4 if arg == "expired" else 5)
                ref = await c.invoke(x, "echo", ["begin", None], deadline=deadline)
                try:
                    pending = (await c.wait(ref)).value
                finally:
                    await c.close(ref)
                tasks.create_task(
                    resume(pending[1], sub.meta["handle_id"], sub.meta["epoch"], deadline)
                )
                return [*pending, deadline]
            if arg == "replay":
                return await c.call(x, "echo", ["resume", last_ticket])
            if arg == "after":
                # 先提交再同步等，检查同一调用号的取消证据可重读。
                ref = await c.invoke(alias, "echo", "write")
                try:
                    r = await c.wait(ref)
                    assert await c.wait(ref) == r
                    return [
                        ref,
                        r.settlement_state,
                        r.dispatch_fact,
                        r.effect_evidence,
                        r.error.code,
                    ]
                finally:
                    await c.close(ref)
            if arg == "running":
                try:
                    await c.wait(ctx.invocation_id)
                except RemoteError as exc:
                    return exc.code
            if arg == "queued":
                queued = await c.invoke(alias, "echo", "write")
                for timeout in (0, 25):
                    try:
                        await c.wait(queued, timeout_ms=timeout, observe_only=bool(timeout))
                    except RemoteError as exc:
                        assert exc.code == "WAIT_TIMEOUT"
                    else:
                        raise AssertionError("副本不应越过原执行")
                return "submitted"
            if arg == "detached":

                async def independent():
                    await c.call(alias, "echo", "write")
                    (root / "background").touch()

                tasks.create_task(independent())
                await asyncio.sleep(0)
                return "submitted"
            if arg == "cross":
                return await c.call(agent, "run", "again")
            if arg == "independent":
                return await c.call(other, "echo", "write")
            if arg in ("same", "alias"):
                return await c.call(x if arg == "same" else alias, "echo", "write")
            if isinstance(arg, dict):
                return await c.call(x, "echo", arg["nested"])
            raise ValueError(arg)

        async def invoke(ctx, action, arg):
            try:
                value = await run(ctx, arg)
            except InvokeRejectedError as exc:
                value = ["rejected", exc.code, exc.receipt is None]
            return ProviderResult(value, "UNKNOWN")

        provider = WithEvents(
            worker.endpoint,
            worker.enrollment,
            schemes,
            open_handler=opened,
            invoke_handler=invoke,
            rpc_payload_actions={"ability": {"echo": ["request"]}} if kind == "ability" else None,
        )
        await provider.serve()


if __name__ == "__main__":
    asyncio.run(serve())
