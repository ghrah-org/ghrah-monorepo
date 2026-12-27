# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""在真实受管连接上积压完整帧，同时保留独立监督通路。"""

import asyncio
import json
import os
import time

import pytest
from _mechanism import bootstrap
from _mechanism.liveness import REVOKED_BODY, barrier
from test_rpc_liveness import service_root as service_root
from test_rpc_liveness import stopped
from test_service_chain import assert_clean
from test_supervision import assert_supervised_clean

from ghrah_kernel.client import RemoteError
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.protocol import Envelope, decode_envelope, encode_envelope


async def observe(host, condition):
    async with asyncio.timeout(4):
        while True:
            stats = await host.control.stats()
            if condition(stats):
                return stats["rpc_control"]
            await asyncio.sleep(0.01)


def report(case, metrics, **times):
    print("RPC_PRESSURE", json.dumps(dict(case=case, metrics=metrics, **times)))


@pytest.mark.parametrize(
    "case", ["resume", "late", "stall", "disconnect", "shutdown", "drain", "revoke"]
)
async def test_provider_pressure(service_root, case):
    root = service_root
    (root / "pressure").touch()
    if case == "late":
        (root / "delay").touch()
    async with bootstrap.open_supervised_chain(exit_ack=True) as host:
        c, supervisor = host.observer, host.supervisor
        old = supervisor.view("tools")["kernel"]["domain_id"]
        path = "/scheme/ability/main"
        handles = [await c.open(path, actions=["echo"]) for _ in range(16)]
        (root / "arm").touch()
        ref = await c.invoke(handles[0], "echo", {"index": 0, "mode": "hold"})
        await barrier(root / "entered-0")
        await barrier(root / "paused")
        bodies = [chr(65 + i) * 59000 for i in range(15)]
        if case == "revoke":
            bodies[-1] = REVOKED_BODY
        refs = [
            await c.invoke(h, "echo", body) for h, body in zip(handles[1:], bodies, strict=True)
        ]
        start = time.monotonic_ns()
        if case == "revoke":
            await c.revoke({"type": "handle", "handle": handles[0]})
            await stopped(c, ref, "REVOKED")
        else:
            assert (await c.cancel(ref))["accepted"]
            await stopped(c, ref)
        assert not (root / "notice").exists()
        assert (await host.control.status(old))["inflight"] == 16
        if case in ("resume", "late", "revoke"):
            if case == "revoke":
                await c.revoke({"type": "handle", "handle": handles[-1]})
                queued = await c.wait(refs[-1])
                assert queued.settlement_state == queued.delivery_status == "REVOKED"
                assert queued.dispatch_fact == queued.effect_evidence == "NOT_DISPATCHED"
            # 读暂停长于回执预算，短于单帧写上限。
            await asyncio.sleep(0.26)
            (root / "resume").touch()
            await barrier(root / "exited-0")
            await barrier(root / "interrupted-0")
            if case == "revoke":
                with pytest.raises(RemoteError) as revoked:
                    await c.invoke(handles[0], "echo", "forbidden")
                assert revoked.value.code == "REVOKED"
            probe = handles[1] if case == "revoke" else handles[0]
            assert await c.call(probe, "echo", "reuse") == "reuse"
            reused = time.monotonic_ns()
            for item, body in zip(refs, bodies, strict=True):
                if case == "revoke" and item == refs[-1]:
                    assert not (root / "forbidden").exists()
                    continue
                assert (await c.wait(item)).value == body
            metrics = await observe(host, lambda s: not s["rpc_control"]["active"])
            last = metrics["last"]
            assert last["queue_us"] >= 200000 and last["write_us"] is not None
            assert not metrics["write_timeouts"]
            if case == "late":
                assert metrics["failed"] == 1 and last["status"] == "reply_timeout"
                (root / "ack").touch()
                await barrier(root / "late")
                assert await c.call(handles[0], "echo", "again") == "again"
            else:
                assert metrics["acknowledged"] == 1 and not metrics["failed"]
            assert supervisor.view("tools")["kernel"]["domain_id"] == old
            report(
                case,
                metrics,
                start=start,
                received=int((root / "notice").read_text()),
                exited=int((root / "exited-0").read_text()),
                reused=reused,
            )
        elif case in ("shutdown", "drain"):
            result = await supervisor.shutdown(mode="now" if case == "shutdown" else "drain")
            assert result["clean"]
            report(case, {"clean": result["clean"]}, start=start, closed=time.monotonic_ns())
            assert result["children_reaped"] and result["calls_settled"]
            assert not result["unfinished"]
        else:
            if case == "disconnect":
                (root / "disconnect").touch()
                (root / "resume").touch()
            new = await supervisor.wait_for(
                "tools",
                lambda s: s["phase"] == "Running" and s["kernel"]["domain_id"] != old,
                timeout=6,
            )
            assert new["restart_count"] == 1
            assert (await host.control.status(old))["reaped"]
            assert any(row["event"] == "endpoint_recovery" for row in supervisor.history)
            assert not (root / "notice").exists()
            for item in refs:
                result = await c.wait(item)
                assert result.settlement_state == "FAILED"
                assert result.effect_evidence == (
                    "UNKNOWN" if result.dispatch_fact == "DISPATCHED" else "NOT_DISPATCHED"
                )
            with pytest.raises(RemoteError) as stale:
                await c.invoke(handles[0], "echo", "old")
            assert stale.value.code == "STALE_REFERENCE"
            fresh = await c.open(path, actions=["echo"])
            assert await c.call(fresh, "echo", "new") == "new"
            await c.close(fresh)
            metrics = await observe(host, lambda s: not s["rpc_control"]["active"])
            assert metrics["write_timeouts"] == int(case == "stall")
            assert metrics["failed"] == 1 and metrics["last"]["status"] == "disconnected"
            report(case, metrics, start=start, recovered=time.monotonic_ns())
        if case not in ("shutdown", "drain"):
            for reference in [ref, *refs, *handles]:
                await c.close(reference)
    assert_supervised_clean(host)
    assert not host.final_report["stats"]["rpc_control"]["active"]


async def test_unread_caller_releases_session():
    ipc = os.environ.get("GHRAH_KERNEL_IPC", "nonblocking")
    async with bootstrap.open_service_chain(raw_peer_ipc=ipc) as host:
        ep = host.peer.rpc.endpoint
        seq = 0

        async def send(op, payload=None, **meta):
            nonlocal seq
            seq += 1
            await ep.send(encode_envelope(Envelope("request", seq, {"op": op, **meta}, payload)))

        async def receive():
            return decode_envelope(await asyncio.wait_for(ep.receive(), 2)).meta

        before = await host.control.stats()
        await send("hello", credential=host.peer_token)
        await send("open", base=(await receive())["ns_root_handle"], path="/scheme/ability/main")
        await send(
            "invoke",
            encode_payload("z" * 59000),
            handle=(await receive())["handle_id"],
            action="echo",
        )
        ref = (await receive())["invocation_id"]
        assert (await host.control.stats())["invocations"] > before["invocations"]
        for _ in range(16):
            await send("wait", invocation=ref, timeout_ms=2000)
        metrics = await observe(
            host,
            lambda s: all(
                s[k] == before[k] for k in ("sessions_active", "handles", "invocations", "objects")
            ),
        )
        assert metrics["write_timeouts"] == 1
        report("caller", metrics)
    assert_clean(host)
