# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""启动对账只使用完整快照及精确的操作身份。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.services import ServiceManager


def domain(key, *, service="worker", name="mine", reaped=False):
    return dict(
        service_key=service,
        spawn_key=key,
        domain_id=name,
        pid=10,
        state="stopped" if reaped else "starting",
        exit_code=1 if reaped else None,
        reaped=reaped,
        schemes={},
    )


def snapshot(*domains, requests=()):
    return {"domains": list(domains), "policy_requests": list(requests), "revision": 1}


@pytest.fixture
def manager():
    client = AsyncMock()
    client.session = {}
    client.process_snapshot.return_value = snapshot()
    client.register.return_value = {"scheme_handles": {}}
    service = Service(SimpleNamespace(kind="worker", key="worker"), (), [], ())
    return ServiceManager(client, {"worker": service})


async def test_wrong_service_same_key_then_late_success(manager):
    client = manager.client

    async def lost(*args, spawn_key, **kwargs):
        client.process_snapshot.return_value = snapshot(
            domain(spawn_key, service="other", name="foreign")
        )
        client.kill.return_value = domain(spawn_key, reaped=True)
        raise TimeoutError("lost")

    client.spawn.side_effect = lost
    with pytest.raises((RuntimeError, TimeoutError)):
        await manager.start("worker")
    client.kill.assert_not_awaited()
    key = client.spawn.await_args.kwargs["spawn_key"]
    with pytest.raises(RuntimeError, match="无法确认"):
        await manager.start("worker")
    client.spawn.assert_awaited_once()
    client.process_snapshot.return_value = snapshot(domain(key))
    await manager.shutdown()
    client.kill.assert_awaited_once_with("mine")
    client.register.assert_not_awaited()


async def watch_rounds(manager, count):
    """模拟通知丢失，只由等待超时触发快照。"""
    manager._booting = False
    rounds = 0

    async def wait(**kwargs):
        nonlocal rounds
        if rounds == count:
            manager._closing = True
        rounds += 1
        raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "no notification"))

    manager.client.wait_supervision.side_effect = wait
    try:
        async with asyncio.timeout(2):
            await manager.watch()
    finally:
        manager._closing = False


async def test_missing_then_reaped_does_not_register_or_kill_twice(manager):
    client = manager.client
    client.spawn.side_effect = TimeoutError("lost")
    with pytest.raises(TimeoutError):
        await manager.start("worker")
    key = client.spawn.await_args.kwargs["spawn_key"]
    pending = manager._reconciliation.pending["worker"]
    assert pending.launch.key == key and pending.generation == 1
    assert pending.intent is manager._intents["worker"]
    assert key in manager.runtime_status()["worker"]["error"]
    with pytest.raises(RuntimeError, match="无法确认"):
        await manager.stop("worker")
    client.process_snapshot.return_value = snapshot(domain(key, reaped=True))
    await watch_rounds(manager, 3)
    assert not manager._reconciliation.pending
    assert manager.runtime_status()["worker"]["phase"] == "stopped"
    client.register.assert_not_awaited()
    client.kill.assert_not_awaited()
    client.call.assert_not_awaited()


async def test_cancelled_inflight_spawn_is_only_reaped(manager):
    entered, release = asyncio.Event(), asyncio.Event()
    client = manager.client

    async def slow(*args, spawn_key, **kwargs):
        entered.set()
        await release.wait()
        return domain(spawn_key)

    client.spawn.side_effect = slow
    async with asyncio.timeout(2):
        start = asyncio.create_task(manager.start("worker"))
        await entered.wait()
        with pytest.raises(RuntimeError, match="无法确认"):
            await manager.stop("worker")
        with pytest.raises(RuntimeError, match="已取消"):
            await start
        pending = manager._reconciliation.pending["worker"]
        assert not pending.request.done()
        release.set()
        await pending.request
        client.kill.return_value = domain(pending.launch.key, reaped=True)
        await watch_rounds(manager, 2)
    client.kill.assert_awaited_once_with("mine")
    client.register.assert_not_awaited()
    assert not manager._reconciliation.pending


async def test_shutdown_reports_unresolved_and_releases_local_wait(manager):
    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    manager.client.spawn.side_effect = blocked
    async with asyncio.timeout(2):
        start = asyncio.create_task(manager.start("worker"))
        await entered.wait()
        key = manager.client.spawn.await_args.kwargs["spawn_key"]
        with pytest.raises(RuntimeError, match=key):
            await manager.shutdown()
        with pytest.raises(RuntimeError, match="已取消"):
            await start
        assert manager._reconciliation.pending["worker"].request.cancelled()
    manager.client.kill.assert_not_awaited()


async def test_authoritative_rejection_allows_new_key(manager):
    from ghrah_kernel.kernel_client import CallResult

    client = manager.client
    error = ErrorRecord("ACCESS_DENIED", "rejected")
    receipt = CallResult("call", "FAILED", "NOT_DISPATCHED", "NOT_DISPATCHED", None, error)
    client.spawn.side_effect = RemoteError(error, receipt=receipt)
    with pytest.raises(RemoteError, match="rejected"):
        await manager.start("worker")
    assert not manager._reconciliation.pending
    client.process_snapshot.assert_not_awaited()
    client.spawn.side_effect = lambda *args, spawn_key, **kwargs: domain(spawn_key)
    assert (await manager.start("worker"))["phase"] == "ready"
    assert len({call.kwargs["spawn_key"] for call in client.spawn.await_args_list}) == 2


@pytest.mark.parametrize("code", ["SNAPSHOT_EXPIRED", "WAIT_TIMEOUT"])
async def test_original_intent_resumes_only_verified_live_domain(manager, code):
    client = manager.client

    async def lost(*args, spawn_key, **kwargs):
        client.process_snapshot.side_effect = [
            RemoteError(ErrorRecord(code, "temporary")),
            snapshot(domain(spawn_key, service="other", name="other"), domain(spawn_key)),
        ]
        raise TimeoutError("missing reply")

    client.spawn.side_effect = lost
    result = await manager.start("worker")
    assert result["instance_id"] == "mine"
    client.register.assert_awaited_once_with("mine", [], "initial")
    client.spawn.assert_awaited_once()
    assert client.process_snapshot.await_count == 2
    assert not manager._reconciliation.pending


async def test_unavailable_dependency_blocks_late_registration(manager):
    from dataclasses import replace

    client = manager.client
    manager.services["dependent"] = replace(manager.services["worker"], dependencies=("worker",))
    client.spawn.side_effect = lambda *args, spawn_key, **kwargs: domain(spawn_key)
    await manager.start("worker")
    old = manager._running["worker"].status

    async def lost(*args, spawn_key, **kwargs):
        client.process_snapshot.return_value = snapshot(
            {**old, "state": "failed", "reaped": True},
            domain(spawn_key, service="dependent", name="late"),
        )
        client.kill.return_value = domain(spawn_key, service="dependent", name="late", reaped=True)
        raise TimeoutError("missing reply")

    client.spawn.side_effect = lost
    with pytest.raises(RuntimeError, match="依赖已失效"):
        await manager.start("dependent")
    client.kill.assert_awaited_once_with("late")
    client.register.assert_awaited_once_with("mine", [], "initial")


async def test_connection_loss_does_not_clear_responsibility_or_spin(manager):
    client = manager.client
    client.spawn.side_effect = TimeoutError("lost")
    client.process_snapshot.side_effect = ConnectionError("closed")
    with pytest.raises(ConnectionError, match="closed"):
        await manager.start("worker")
    client.process_snapshot.assert_awaited_once()
    assert "worker" in manager._reconciliation.pending
    with pytest.raises(ConnectionError, match="closed"):
        await manager.shutdown()
    assert client.process_snapshot.await_count == 2


async def test_exit_ack_waits_for_cleanup_and_stale_policy_then_retries_same_identity(manager):
    client = manager.client
    client.exit_ack_enabled = True
    client.session = {"proc_handle": "proc"}
    manager = ServiceManager(client, manager.services)
    client.spawn.side_effect = lambda *args, spawn_key, **kwargs: domain(spawn_key)
    client.register.return_value = {"scheme_handles": {"worker": "root"}}
    await manager.start("worker")
    key = client.spawn.await_args.kwargs["spawn_key"]
    terminal = domain(key, reaped=True)
    pending = {"domain_id": "mine", "invocation_id": "timeout"}
    identity = {"service_key": "worker", "spawn_key": key, "domain_id": "mine"}
    events = []

    async def ack(handle, action, args):
        assert handle == "proc" and action == "ack_exit" and args == identity
        events.append(action)
        if events.count(action) == 1:
            raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "lost"))
        return {**args, "confirmed": True}

    client.call.side_effect = ack
    client.close.side_effect = lambda handle: events.append("close")
    client.ack_policy.side_effect = lambda req, decision: events.append(decision)
    client.process_snapshot.side_effect = [
        snapshot(terminal),
        snapshot(terminal, requests=[pending]),
        snapshot(terminal),
        snapshot(terminal),
    ]
    await watch_rounds(manager, 4)
    assert events == ["close", "stale", "ack_exit", "ack_exit"]
    assert not manager._reconciliation.exits.pending
    client.kill.assert_not_awaited()


async def test_exit_cleanup_failure_never_acknowledges(manager):
    client = manager.client
    client.exit_ack_enabled = True
    manager = ServiceManager(client, manager.services)
    client.spawn.side_effect = lambda *args, spawn_key, **kwargs: domain(spawn_key)
    client.register.return_value = {"scheme_handles": {"worker": "root"}}
    await manager.start("worker")
    key = client.spawn.await_args.kwargs["spawn_key"]
    client.process_snapshot.return_value = snapshot(domain(key, reaped=True))
    client.close.side_effect = RemoteError(ErrorRecord("CALL_FAILED", "failed"))
    await watch_rounds(manager, 2)
    assert "failed" in manager.failed["worker"]
    client.call.assert_not_awaited()
    assert not manager._reconciliation.exits.pending


async def test_real_lost_spawn_receipt_recovers_only_matching_service(monkeypatch):
    import os
    from pathlib import Path

    if os.name == "nt":
        pytest.skip("机制夹具使用 POSIX 文件描述符")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ghrah-kernel/tests"))
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog

    service = Service(
        mechanism_catalog().select("ability", "ability"), (), SERVICE_SCHEMES["ability"], ()
    )
    async with open_service_chain(assemble=False) as host:
        client = host.control
        spawn = client.spawn
        identities = {}

        async def lost(service_key, kind, *, spawn_key, **kwargs):
            for name in ("other", service_key):
                status = await spawn(name, kind, spawn_key=spawn_key, **kwargs)
                identities[name] = status["domain_id"]
            raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "回执丢失"))

        monkeypatch.setattr(client, "spawn", lost)
        manager = ServiceManager(client, {"worker": service})
        await manager.boot(("worker",), agent_subject=None)
        assert manager._running["worker"].domain_id == identities["worker"]
        assert not client.exit_ack_enabled
        assert await manager.shutdown() == ["worker"]
        assert (await client.status(identities["worker"]))["reaped"]
        assert not (await client.status(identities["other"]))["reaped"]
        assert (await client.kill(identities["other"]))["reaped"]
    assert host.control.shutdown_report["clean"]


async def test_late_spawn_during_shutdown_is_reaped_before_success(manager):
    entered = asyncio.Event()
    release = asyncio.Event()
    client = manager.client

    async def slow(*args, spawn_key, **kwargs):
        entered.set()
        await release.wait()
        client.kill.return_value = domain(spawn_key, reaped=True)
        return domain(spawn_key)

    async def missing():
        release.set()
        return snapshot()

    client.spawn.side_effect = slow
    client.process_snapshot.side_effect = missing
    async with asyncio.timeout(2):
        start = asyncio.create_task(manager.start("worker"))
        await entered.wait()
        assert await manager.shutdown() == []
        with pytest.raises(RuntimeError, match="已取消"):
            await start
    client.kill.assert_awaited_once_with("mine")
    assert not manager._reconciliation.pending
    client.register.assert_not_awaited()


async def test_persistent_snapshot_expiry_has_a_retry_limit(manager):
    client = manager.client
    client.process_snapshot.side_effect = RemoteError(ErrorRecord("SNAPSHOT_EXPIRED", "expired"))
    with pytest.raises(RemoteError, match="expired"):
        await watch_rounds(manager, 10)
    assert client.process_snapshot.await_count == 6
    client.kill.assert_not_awaited()


async def test_unknown_effect_is_not_a_rejection(manager):
    from ghrah_kernel.kernel_client import CallResult

    client = manager.client
    error = ErrorRecord("PROVIDER_UNAVAILABLE", "unknown")
    receipt = CallResult("call", "FAILED", "DISPATCHED", "UNKNOWN", None, error)
    client.spawn.side_effect = RemoteError(error, receipt=receipt)
    with pytest.raises(RemoteError, match="unknown"):
        await manager.start("worker")
    with pytest.raises(RuntimeError, match="无法确认"):
        await manager.start("worker")
    client.spawn.assert_awaited_once()
    assert "worker" in manager._reconciliation.pending
