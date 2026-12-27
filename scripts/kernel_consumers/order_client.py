# SPDX-License-Identifier: Apache-2.0
"""受管 Python 订单客户与审计回调。所有业务读写都使用已安装的普通 SDK。"""

import asyncio
import json
import traceback
from dataclasses import asdict
from pathlib import Path

from ghrah_kernel.client import InvokeRejectedError, RemoteError
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
    {"name": "audit", "contract": "example.audit/v1", "actions": ["audit"]},
]
ORDERS = "/rpc/node"
ORDER = dict(id="订单-01", amount=2800, data="AAH/QA==", principal="forged", sync_parent="forged")
EFFECT = "PROVIDER_REPORTED_EFFECT"
NONE = "PROVIDER_REPORTED_NO_EFFECT"


async def _barrier(path):
    async with asyncio.timeout(5):
        while not path.exists():
            await asyncio.sleep(0.005)


async def _receipt(caller, handle, order):
    ref = await caller.invoke(handle, "submit", order)
    try:
        return await caller.wait(ref)
    finally:
        await caller.close(ref)


async def _stop(caller, exchange, mode):
    handle = await caller.open(ORDERS, actions=["submit", "read"])
    refs = []
    try:
        first = await caller.invoke(handle, "submit", dict(hold=True, id=mode))
        refs.append(first)
        await _barrier(exchange / f"{mode}.entered")
        try:
            await caller.wait(first, timeout_ms=10)
        except RemoteError as exc:
            assert exc.code == "WAIT_TIMEOUT"
        else:
            raise AssertionError("处理器尚未退出")
        if mode == "cancel":
            assert (await caller.cancel(first))["accepted"]
        else:
            queued = await caller.invoke(handle, "submit", dict(ORDER, id="queued"))
            refs.append(queued)
            await caller.revoke({"type": "handle", "handle": handle})
            pending = await caller.wait(queued)
            assert pending.settlement_state == pending.delivery_status == "REVOKED"
            assert pending.dispatch_fact == pending.effect_evidence == "NOT_DISPATCHED"
        active = await caller.wait(first)
        await _barrier(exchange / f"{mode}.aborted")
        assert active.dispatch_fact == "DISPATCHED" and active.value is None
        assert active.settlement_state == ("CANCELLED" if mode == "cancel" else "REVOKED")
        assert active.effect_evidence in (NONE, "UNKNOWN")
        if mode == "cancel":
            assert len(await caller.call(handle, "read", None)) == 1
        else:
            assert active.delivery_status == "REVOKED"
        return [asdict(active)] if mode == "cancel" else [asdict(active), asdict(pending)]
    finally:
        for ref in refs:
            await caller.close(ref)
        await caller.close(handle)


async def _exercise(caller, exchange):
    assert caller.session["rpc_dependency_v1"]
    read = await caller.open(ORDERS, actions=["read", "callback"])
    try:
        try:
            await caller.invoke(read, "submit", ORDER)
        except InvokeRejectedError as exc:
            assert exc.code == "ACCESS_DENIED"
        else:
            raise AssertionError("只读句柄不应写入")
        assert await caller.call(read, "read", None) == []
        callbacks = {}
        for mode in ("reject", "withdraw", "independent"):
            value, writes = await caller.call(read, "callback", {"begin": mode})
            if mode == "reject":
                assert value == "WAIT_CYCLE" and writes == 0
            elif mode == "withdraw":
                assert value[0].startswith("invocation:") and writes == 0
                assert value[1:] == ["CANCELLED", "NOT_DISPATCHED", "NOT_DISPATCHED", "WAIT_CYCLE"]
            else:
                assert writes == value == 1
            callbacks[mode] = [value, writes]
        handle = await caller.open(ORDERS, actions=["submit"])
        ref = await caller.invoke(handle, "submit", ORDER)
        try:
            first = await caller.wait(ref)
            assert first.settlement_state == "COMPLETED" and first.dispatch_fact == "DISPATCHED"
            assert first.effect_evidence == EFFECT and first.delivery_status == "DELIVERED"
            assert first.error is None and first.value == dict(
                id=ORDER["id"], amount=2800, data=ORDER["data"], owner='["ghrah","python"]'
            )
            await caller.revoke({"type": "handle", "handle": handle})
            revoked = await caller.wait(ref)
            assert revoked.value is None and revoked.delivery_status == "REVOKED"
            assert revoked.effect_evidence == EFFECT and revoked.settlement_state == "COMPLETED"
            try:
                await caller.invoke(handle, "submit", ORDER)
            except InvokeRejectedError as exc:
                assert exc.code == "REVOKED"
            else:
                raise AssertionError("已撤销的句柄不能提交")
        finally:
            await caller.close(ref)
            await caller.close(handle)
        fresh = await caller.open(ORDERS, actions=["submit"])
        try:
            replay = await _receipt(caller, fresh, ORDER)
            assert replay.value == first.value and replay.effect_evidence == NONE
            conflict = await _receipt(caller, fresh, dict(ORDER, amount=1))
            assert conflict.error.code == "CONFLICT" and conflict.effect_evidence == NONE
        finally:
            await caller.close(fresh)
        cancel = await _stop(caller, exchange, "cancel")
        revoke = await _stop(caller, exchange, "revoke")
        rows = await caller.call(read, "read", None)
        assert rows == [first.value]
        return dict(
            callbacks=callbacks,
            denied_action="ACCESS_DENIED",
            first=asdict(first),
            revoked=asdict(revoked),
            old_handle="REVOKED",
            replay=asdict(replay),
            conflict=asdict(conflict),
            cancel=cancel,
            revoke=revoke,
            rows=rows,
        )
    finally:
        await caller.close(read)


async def _run(caller, exchange):
    await _barrier(exchange / "start")
    try:
        result = await _exercise(caller, exchange)
    except Exception:
        result = {"failure": traceback.format_exc()}
    tmp = exchange / "order.tmp"
    tmp.write_text(json.dumps(result, ensure_ascii=False))
    tmp.rename(exchange / "order.json")


async def main() -> None:
    """作为订单客户启动，并独立响应来自 Node 的审计请求。"""
    async with connect_worker() as worker, asyncio.TaskGroup() as tasks:
        config = worker.configuration
        caller = worker.caller
        writes = 0

        def opened(ctx, path):
            grant = config["entry_grants"].get(ctx.principal)
            if not grant or path != "/":
                raise ProviderFault("ACCESS_DENIED", "缺少授权", effect="NO_EFFECT")
            return dict(
                result="opened",
                provider_object_id="audit",
                actions=["audit"],
                grant=dict(grant, expiry=float("inf")),
            )

        async def invoke(ctx, action, arg):
            nonlocal writes
            if action == "ready":
                return ProviderResult({"status": "ready"}, "NO_EFFECT")
            assert ctx.principal == '["ghrah","node"]'
            if arg == "record":
                writes += 1
                return ProviderResult(writes, "EFFECT_OCCURRED")
            if arg == "count":
                return ProviderResult(writes, "NO_EFFECT")
            node = await caller.open(ORDERS, actions=["callback"])
            try:
                result = await caller.call(node, "callback", arg)
                return ProviderResult(
                    result, "EFFECT_OCCURRED" if arg["mode"] == "independent" else "NO_EFFECT"
                )
            finally:
                await caller.close(node)

        tasks.create_task(_run(caller, Path(config["exchange"])))
        await Provider(
            worker.endpoint, worker.enrollment, SCHEMES, open_handler=opened, invoke_handler=invoke
        ).serve()


if __name__ == "__main__":
    asyncio.run(main())
