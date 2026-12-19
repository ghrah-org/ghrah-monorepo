# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""正式 Manager 对受管调用超时的监督和收尾。"""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.services import ServiceManager


@pytest.fixture
async def managed(monkeypatch):
    """复用内核的真实子进程和受管服务夹具，交给正式 Manager 启停。"""
    if os.name == "nt":
        pytest.skip("机制夹具使用 POSIX 文件描述符")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ghrah-kernel/tests"))
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog

    service = Service(
        mechanism_catalog().select("ability", "ability", "normal"),
        (),
        SERVICE_SCHEMES["ability"],
        (),
    )
    async with open_service_chain(assemble=False) as host:
        decisions = {}
        manager = ServiceManager(host.control, {"tools": service})
        await manager.boot(("tools",), agent_subject=None)
        try:
            yield host, manager, decisions
        finally:
            await manager.shutdown()
    assert host.control.shutdown_report["clean"]
    assert not host.final_report["unhandled_policy"]
    assert len(host.final_report["policy_decisions"]) == len(decisions)
    assert {
        record["invocation_id"]: (record["domain_id"], record["decision"])
        for record in host.final_report["policy_decisions"]
    } == decisions


@asynccontextmanager
async def _watch(manager):
    task = asyncio.create_task(manager.watch())
    try:
        yield
    finally:
        task.cancel()
        (result,) = await asyncio.gather(task, return_exceptions=True)
        if not task.cancelled():
            raise AssertionError(f"监督提前退出：{result}")


async def _expire(client, handle, timeout_ms=200):
    ref = await client.invoke(handle, "delay", {"gate": "blocked"}, timeout_ms=timeout_ms)
    try:
        result = await client.wait(ref)
        assert result.settlement_state == "TIMED_OUT"
        assert result.dispatch_fact == ("DISPATCHED" if timeout_ms > 0 else "NOT_DISPATCHED")
        assert result.policy_action_required is (timeout_ms > 0)
        return ref
    finally:
        await client.close(ref)


async def _wait_for_clear(client):
    async with asyncio.timeout(4):
        while (await client.process_snapshot())["policy_requests"]:
            await asyncio.sleep(0.02)


async def test_timeout_backlog_releases_quota_for_another_session(managed):
    """监督通知溢出时也能从快照收回全部额度，保留原服务和调用结果。"""
    host, manager, decisions = managed
    admin, peer = host.control, host.peer
    await peer.hello(host.peer_token, requires_ns_root=False, accept_transfers=True)
    instance = manager._running["tools"]
    root = instance.handles["ability"]
    handles = [await admin.open("/", base=root) for _ in range(8)]
    receipt = await admin.dup(
        handles[0], actions=["echo"], target_session=peer.session["session_id"]
    )
    target = receipt["handle_id"]
    await _expire(admin, root, -1)
    assert not (await admin.process_snapshot())["policy_requests"]
    # 暂缓监督直至策略记录满，调用方已逐条关闭自己的观察记录。
    expired = set()
    for _ in range(8):
        expired.update(await asyncio.gather(*(_expire(admin, h) for h in handles)))
    pending = (await admin.process_snapshot())["policy_requests"]
    assert len(pending) == 64
    assert {entry["invocation_id"] for entry in pending} == expired
    with pytest.raises(RemoteError) as error:
        await peer.invoke(target, "echo", {}, timeout_ms=1000)
    assert error.value.code == "QUOTA_EXCEEDED"

    async with _watch(manager):
        await _wait_for_clear(admin)
        assert manager._running["tools"] is instance
        ref = await peer.invoke(target, "echo", {"ok": True}, timeout_ms=1000)
        assert (await peer.wait(ref)).value == {"ok": True}
        await peer.close(ref)
    await peer.close(target)
    for handle in handles:
        await admin.close(handle)
    decisions.update(dict.fromkeys(expired, (instance.domain_id, "keep")))


async def test_shutdown_settles_pending_after_last_service_stops(managed):
    """即使监督任务已经取消、最后一个域已回收，停机仍确认遗留待办。"""
    host, manager, decisions = managed
    await _retire_history(host.control)
    instance = manager._running["tools"]
    ref = await _expire(host.control, instance.handles["ability"])
    await manager.stop("tools")
    decisions[ref] = (instance.domain_id, "stale")


async def _retire_history(client):
    """在原域和超时待办之间插入跨页的历史，保留关机摘要所需空间。"""
    record = await client.spawn("retired", "ability", spawn_key="x" * 52_000)
    assert (await client.kill(record["domain_id"]))["reaped"]


async def test_boot_timeout_does_not_wait_for_graph_lock_or_change_call_result(managed):
    """模拟引导尚未结束，服务忽略取消并迟到答复时保留原结算。"""
    host, manager, decisions = managed
    admin = host.control
    instance = manager._running["tools"]
    root = instance.handles["ability"]
    handle = await admin.open("/", base=root)
    ref = await admin.invoke(
        handle, "delay", {"gate": "late", "ignore_cancel": True}, timeout_ms=200
    )
    try:
        result = await admin.wait(ref)
        assert result.settlement_state == "TIMED_OUT"
        assert result.effect_evidence == "UNKNOWN"
        manager._booting = True
        async with manager._lock, _watch(manager):
            await _wait_for_clear(admin)
        await admin.call(root, "release", {"gate": "late"})
        assert await admin.call(handle, "echo", "alive") == "alive"
        assert await admin.wait(ref) == result
        decisions[ref] = (instance.domain_id, "keep")
    finally:
        manager._booting = False
        await admin.close(ref)
        await admin.close(handle)


@pytest.mark.parametrize("restart", [False, True])
async def test_watch_settles_retired_domain_even_when_notification_is_lost(
    managed, monkeypatch, restart
):
    """监督等候超时也检查快照，旧域退场后既不漏收也不误伤替代域。"""
    host, manager, decisions = managed
    admin = host.control
    original = manager._running["tools"]
    await _retire_history(admin)
    ref = await _expire(admin, original.handles["ability"])
    await manager.stop("tools")
    if restart:
        await manager.start("tools")
        replacement = manager._running["tools"]
        assert replacement.domain_id != original.domain_id

    async def no_event(*, timeout_ms):
        await asyncio.sleep(0.01)
        raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "没有新通知"))

    monkeypatch.setattr(admin, "wait_supervision", no_event)
    async with _watch(manager):
        await _wait_for_clear(admin)
        if restart:
            assert manager._running["tools"] is replacement
            assert await admin.call(replacement.handles["ability"], "echo", {"ok": 1}) == {"ok": 1}
    decisions[ref] = (original.domain_id, "stale")


async def test_lost_ack_repeats_the_original_decision(managed, monkeypatch):
    """首次确认已生效但回执丢失时，按相同调用和域重试且只形成一条决定。"""
    host, manager, decisions = managed
    admin = host.control
    instance = manager._running["tools"]
    ref = await _expire(admin, instance.handles["ability"])
    original = admin.ack_policy
    attempts = []
    retried = asyncio.Event()

    async def lose_first_reply(record, decision):
        attempts.append((record["invocation_id"], record["domain_id"], decision))
        reply = await original(record, decision)
        if len(attempts) == 1:
            raise TimeoutError
        retried.set()
        return reply

    monkeypatch.setattr(admin, "ack_policy", lose_first_reply)
    async with _watch(manager):
        await asyncio.wait_for(retried.wait(), 3)
        assert attempts == [(ref, instance.domain_id, "keep")] * 2
        assert not (await admin.process_snapshot())["policy_requests"]
    decisions[ref] = (instance.domain_id, "keep")


@pytest.mark.skipif(os.name == "nt", reason="机制夹具使用 POSIX 文件描述符")
async def test_shutdown_confirms_paged_history_only_after_timeout_decisions(monkeypatch):
    """积累跨帧退出历史，将不同代次的超时保留到最终收尾。"""
    from ghrah_kernel.payloads import encode_payload
    from ghrah_kernel.wire import MAX_MESSAGE_BYTES

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ghrah-kernel/tests"))
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog

    service = Service(
        mechanism_catalog().select("ability", "ability"), (), SERVICE_SCHEMES["ability"], ()
    )
    worker = "rotating-" + "x" * 1500
    expired, domains = {}, []
    async with open_service_chain(assemble=False, exit_ack=True) as host:
        client = host.control
        manager = ServiceManager(client, {worker: service})
        for index in range(40):
            current = await manager.start(worker)
            domain = current["instance_id"]
            domains.append(domain)
            if index in (0, 20, 39):
                ref = await _expire(client, manager._running[worker].handles["ability"])
                expired[ref] = domain
            if index != 39:
                await manager.stop(worker)
        snapshot = await client.process_snapshot()
        assert len(encode_payload(snapshot)) > MAX_MESSAGE_BYTES
        assert {d["domain_id"] for d in snapshot["domains"]} == set(domains)
        assert {
            item["invocation_id"]: item["domain_id"] for item in snapshot["policy_requests"]
        } == expired
        assert await manager.shutdown() == [worker]
        final = await client.process_snapshot()
        assert not final["domains"] and not final["policy_requests"]
        assert not manager._reconciliation.exits.pending
        assert not manager._running and not manager._intents
    report = client.shutdown_report
    assert report["clean"] and report["domains_truncated"]
    assert report["domain_count"] == report["stats"]["domains_confirmed"] == len(set(domains)) == 40
    assert not host.final_report["errors"] and not host.final_report["unhandled_policy"]
    assert {
        item["invocation_id"]: (item["domain_id"], item["decision"])
        for item in host.final_report["policy_decisions"]
    } == {ref: (domain, "stale") for ref, domain in expired.items()}
