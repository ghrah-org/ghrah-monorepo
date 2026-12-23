# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""用事件固定并发顺序，超时只用于发现死等。"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.protocol import ErrorRecord
from ghrah_service_manager.agent_intents import open_agent_intents
from ghrah_service_manager.bindings import BindingPublisher
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.observer_publication import ObserverPublications
from ghrah_service_manager.services import ServiceManager


@pytest.fixture
def manager():
    client = AsyncMock()
    domains = {}

    def spawn(service, kind, *, spawn_key, **kwargs):
        pid = len(domains) + 1
        ref = f"{service}:{pid}"
        domains[ref] = dict(
            domain_id=ref,
            pid=pid,
            service_key=service,
            spawn_key=spawn_key,
            reaped=False,
            exit_code=None,
            state="ready",
        )
        return domains[ref].copy()

    def kill(ref):
        domains[ref].update(reaped=True, exit_code=0, state="stopped")
        return domains[ref].copy()

    client.spawn.side_effect = spawn
    client.kill.side_effect = kill
    client.process_snapshot.side_effect = lambda: {
        "domains": [d.copy() for d in domains.values()],
        "policy_requests": [],
    }
    client.register.return_value = {"scheme_handles": {}}
    base = Service(SimpleNamespace(kind="worker", key="worker"), (), [], ())
    return ServiceManager(
        client,
        {
            "base": base,
            "other": base,
            "child": replace(base, dependencies=("base",)),
            "leaf": replace(base, dependencies=("child",)),
        },
    )


async def test_dependency_is_reserved_before_spawn_and_held_until_reaped(manager):
    await manager.start("base")
    spawn, kill = manager.client.spawn.side_effect, manager.client.kill.side_effect
    entered, release, killing, reaped = (asyncio.Event() for _ in range(4))

    async def gated_spawn(*args, **kwargs):
        entered.set()
        await release.wait()
        return spawn(*args, **kwargs)

    async def gated_kill(ref):
        killing.set()
        await reaped.wait()
        return kill(ref)

    manager.client.spawn.side_effect = gated_spawn
    manager.client.kill.side_effect = gated_kill
    async with asyncio.timeout(3):
        child = asyncio.create_task(manager.start("child"))
        await entered.wait()
        assert "child" not in manager._running
        with pytest.raises(ValueError, match="依赖者：child"):
            await manager.stop("base")
        release.set()
        assert (await child)["phase"] == "ready"
        with pytest.raises(ValueError, match="依赖者：child"):
            await manager.stop("base")
        stop = asyncio.create_task(manager.stop("child"))
        await killing.wait()
        assert manager.runtime_status()["child"]["phase"] == "stopping"
        with pytest.raises(ValueError, match="依赖者：child"):
            await manager.stop("base")
        with pytest.raises(ValueError, match="缺少就绪依赖"):
            await manager.start("leaf")
        reaped.set()
        await stop
        await manager.stop("base")


async def test_cancelled_stop_waiter_cannot_orphan_cleanup_or_remove_next_generation(manager):
    first = await manager.start("base")
    await manager.start("other")
    entered, release = asyncio.Event(), asyncio.Event()
    kill = manager.client.kill.side_effect

    async def delayed(ref):
        if ref == first["instance_id"]:
            entered.set()
            await release.wait()
        return kill(ref)

    manager.client.kill.side_effect = delayed
    async with asyncio.timeout(3):
        stop = asyncio.create_task(manager.stop("base"))
        await entered.wait()
        stop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop
        replacement = manager._job("base")
        await manager.stop("other")
        assert not replacement.done()
        assert manager.client.spawn.await_count == 2
        release.set()
        assert (await replacement)["instance_id"] != first["instance_id"]
        assert manager.client.kill.await_count == 2


@pytest.mark.parametrize("reverse", [True, False])
async def test_crossed_start_and_shutdown_are_independent_of_attach_order(manager, reverse):
    await manager.start("base")
    entered = {key: asyncio.Event() for key in ("other", "child")}
    release = {key: asyncio.Event() for key in entered}

    async def hook(key, action, args):
        if key in entered and action == "ready":
            entered[key].set()
            await release[key].wait()
        return {}

    manager._hook = hook
    async with asyncio.timeout(3):
        jobs = {key: manager._job(key) for key in entered}
        await asyncio.gather(*(event.wait() for event in entered.values()))
        for key in reversed(entered) if reverse else entered:
            release[key].set()
            assert (await jobs[key])["phase"] == "ready"
        await manager.start("leaf")
        assert await manager.shutdown() == ["leaf", "child", "other", "base"]
        assert not manager._running and not manager._graph.reservations


async def test_shutdown_cancels_all_activations_before_reaping_dependencies(manager):
    await manager.start("base")
    entered = {key: asyncio.Event() for key in ("other", "child")}

    async def blocked(key, action, args):
        if action == "ready":
            entered[key].set()
            await asyncio.Event().wait()
        return {}

    manager._hook = blocked
    async with asyncio.timeout(3):
        jobs = [manager._job(key) for key in entered]
        await asyncio.gather(*(event.wait() for event in entered.values()))
        assert await manager.shutdown() == ["child", "other", "base"]
        for job in jobs:
            with pytest.raises(RuntimeError, match="已取消"):
                await job
        assert manager.client.kill.await_count == 3
        with pytest.raises(ValueError, match="关闭"):
            await manager.start("base")


async def test_loss_cancels_inflight_dependent_and_replacement_uses_only_new_parent(manager):
    await manager.start("base")
    await manager.start("child")
    first = manager._running["base"]
    entered = asyncio.Event()
    admitted = []

    async def hook(key, action, args):
        if key == "leaf" and action == "ready" and not entered.is_set():
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                pass
        if action == "admit":
            admitted.append(manager._running[key].domain_id)
        return {}

    manager._hook = hook
    async with asyncio.timeout(3):
        leaf = manager._job("leaf")
        await entered.wait()
        lost = {**first.status, "state": "failed", "exit_code": 1, "reaped": True}
        await manager._reconciliation._retire_exits({first.domain_id: lost})
        with pytest.raises(RuntimeError, match="已取消|依赖已失效"):
            await leaf
        assert not admitted and not manager._running
        assert [call.args[0] for call in manager.client.kill.await_args_list] == [
            "leaf:3",
            "child:2",
        ]
        current = await manager.start("base")
        await manager.start("child")
        await manager._reconciliation._retire_exits({first.domain_id: lost})
        assert admitted == [current["instance_id"]]
        assert (await manager.snapshot()).services["child"]["phase"] == "ready"


@pytest.mark.parametrize("unknown", [False, True])
async def test_partial_admission_unwinds_only_possible_effects_in_reverse(manager, unknown):
    manager.services["child"] = replace(manager.services["child"], dependencies=("base", "other"))
    await manager.start("base")
    await manager.start("other")
    calls = []

    async def hook(key, action, args):
        if action == "ready":
            return {}
        calls.append((key, action))
        if (key, action) == ("other", "admit"):
            error = ErrorRecord("CALL_FAILED", "接纳失败")
            effect = "UNKNOWN" if unknown else "PROVIDER_REPORTED_NO_EFFECT"
            receipt = CallResult("call", "FAILED", "DISPATCHED", effect, None, error)
            raise RemoteError(error, receipt=receipt)
        return {}

    manager._hook = hook
    with pytest.raises(RemoteError, match="接纳失败"):
        await manager.start("child")
    assert calls == [
        ("base", "admit"),
        ("base", "admit_executor"),
        ("other", "admit"),
        *([("other", "withdraw")] if unknown else []),
        ("base", "withdraw_executor"),
        ("base", "withdraw"),
    ]
    assert "child" not in manager._running


async def test_project_agent_reserves_host_and_can_be_stopped_during_ready(manager, tmp_path):
    identity = {"agent_id": "a" * 32, "project_id": "b" * 32}
    other = {"agent_id": "c" * 32, "project_id": "b" * 32}
    entered = asyncio.Event()

    async def hook(key, action, args):
        if action == "ready" and args.get("agent_id") == identity["agent_id"]:
            entered.set()
            await asyncio.Event().wait()
        return {**args, "config_revision": 0} if action == "ready" else args

    with open_agent_intents(tmp_path) as intents:
        manager = ServiceManager(manager.client, manager.services, "child", intents)
        await manager.start("base")
        manager._hook = hook
        async with asyncio.timeout(3):
            start = asyncio.create_task(manager.project_agent("start", identity))
            await entered.wait()
            with pytest.raises(ValueError, match="依赖者"):
                await manager.stop("base")
            assert (await manager.project_agent("start", other))["phase"] == "ready"
            assert (await manager.project_agent("stop", identity))["phase"] == "disabled"
            with pytest.raises(RuntimeError, match="已取消"):
                await start
            assert intents.running() == [other]
            await manager.shutdown()


async def test_late_admit_cannot_publish_old_instance_after_replacement():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def hook(key, action, args, instance):
        if action == "admit" and args["generation"] == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
        calls.append((action, args["generation"]))
        return {}

    publications = ObserverPublications({"publisher": "gateway"}, hook)
    first, second, gateway = (SimpleNamespace(domain_id=str(i)) for i in range(3))
    async with asyncio.timeout(3):
        publications.ready("gateway", gateway)
        publications.ready("publisher", first)
        await entered.wait()
        old = publications._jobs["publisher"].task
        withdrawals = publications.retire("publisher", first)
        publications.ready("publisher", second)
        await publications._jobs["publisher"].task
        release.set()
        await asyncio.gather(old, *withdrawals)
        assert ("publish_ui", 1) not in calls
        assert ("withdraw", 1) in calls and ("publish_ui", 2) in calls
        assert publications.status("publisher")["observer_publication"]["phase"] == "published"
        await publications.close()


async def test_late_withdrawal_receipt_does_not_roll_back_path_revision():
    client = AsyncMock()
    publisher = BindingPublisher(client)
    entered, release = asyncio.Event(), asyncio.Event()

    async def send(handle, action, args):
        (change,) = args["changes"]
        if change["domain_id"] == "original":
            entered.set()
            await release.wait()
            return {"revisions": {"/path": 2}}
        return {"revisions": {"/path": 3}}

    client.call.side_effect = send
    async with asyncio.timeout(3):
        withdrawal = publisher.batch({"/path": None}, revision={"/path": 1}, domain="original")
        old = asyncio.create_task(publisher.commit(withdrawal))
        await entered.wait()
        current = publisher.batch({"/path": {"domain_id": "new"}}, revision={"/path": 2})
        await publisher.commit(current)
        release.set()
        assert await old == {"/path": 2}
        assert publisher.revisions == {"/path": 3}


async def test_shutdown_waits_for_inflight_confirmation_without_second_submit(manager):
    client = manager.client
    client.exit_ack_enabled = True
    client.session = {"proc_handle": "proc"}
    manager = ServiceManager(client, manager.services)
    await manager.boot(("base",), agent_subject=None)
    await manager.stop("base")
    entered, release = asyncio.Event(), asyncio.Event()

    async def acknowledge(handle, action, args):
        assert action == "ack_exit"
        entered.set()
        await release.wait()
        return {**args, "confirmed": True}

    client.call.side_effect = acknowledge
    async with asyncio.timeout(3):
        watch = asyncio.create_task(manager.watch())
        await entered.wait()
        shutdown = asyncio.create_task(manager.shutdown())
        while not manager._closing:
            await asyncio.sleep(0)
        release.set()
        await asyncio.gather(shutdown, watch)
    client.call.assert_awaited_once()
    assert not manager._reconciliation.exits.pending


async def test_failed_withdrawal_stays_owned_and_retries_only_unsettled_step(manager):
    await manager.start("base")
    attempts = []

    async def hook(key, action, args):
        if action.startswith("withdraw"):
            attempts.append((action, args["domain_id"]))
            if action == "withdraw" and len(attempts) == 2:
                raise TimeoutError("撤回结果未知")
        return {}

    manager._hook = hook
    child = await manager.start("child")
    with pytest.raises(RuntimeError, match="撤回结果未知"):
        await manager.stop("child")
    assert manager._running["child"].status["reaped"]
    with pytest.raises(ValueError, match="依赖者"):
        await manager.stop("base")
    await manager.stop("child")
    assert attempts == [
        (action, child["instance_id"]) for action in ("withdraw_executor", "withdraw", "withdraw")
    ]
    manager.client.kill.assert_awaited_once()
    assert not manager._reconciliation.exits.pending


async def test_deadline_cannot_commit_ready_when_hook_swallows_cancellation(manager):
    service = manager.services["base"]
    manager.services["base"] = replace(
        service, start_policy=replace(service.start_policy, timeout_ms=50)
    )

    async def hook(key, action, args):
        if action == "ready":
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                pass
        return {}

    manager._hook = hook
    with pytest.raises(TimeoutError):
        await manager.start("base")
    assert not manager._running
    manager.client.kill.assert_awaited_once()


async def test_unconfirmed_kill_blocks_restart_until_stop_reconciles_original_domain(manager):
    started = await manager.start("base")
    kill = manager.client.kill.side_effect
    manager.client.kill.side_effect = lambda ref: manager._running["base"].status
    with pytest.raises(RuntimeError, match="未确认服务退出"):
        await manager.stop("base")
    with pytest.raises(RuntimeError, match="尚未退场"):
        await manager.start("base")
    manager.client.spawn.assert_awaited_once()
    manager.client.kill.side_effect = kill
    assert (await manager.stop("base"))["phase"] == "stopped"
    assert (await manager.start("base"))["instance_id"] != started["instance_id"]


async def test_reverse_dependency_lists_can_admit_at_the_same_time(manager):
    await manager.start("base")
    await manager.start("other")
    order = {"child": ("base", "other"), "leaf": ("other", "base")}
    for key, deps in order.items():
        manager.services[key] = replace(manager.services[key], dependencies=deps)
    arrived = asyncio.Barrier(2)
    calls = {"child": [], "leaf": []}

    async def hook(key, action, args):
        if action == "admit":
            assert not manager._lock.locked()
            calls[args["service"]].append(key)
            await arrived.wait()
        return {}

    manager._hook = hook
    async with asyncio.timeout(3):
        await asyncio.gather(manager.start("child"), manager.start("leaf"))
        assert {key: tuple(deps) for key, deps in calls.items()} == order
        stopped = await manager.shutdown()
        assert set(stopped[:2]) == {"child", "leaf"}


async def test_stop_reply_describes_retired_instance_even_when_restart_is_queued(manager):
    await manager.start("base")
    entered, release = asyncio.Event(), asyncio.Event()

    async def drain(*args, **kwargs):
        entered.set()
        await release.wait()

    manager.client.drain.side_effect = drain
    async with asyncio.timeout(3):
        stop = asyncio.create_task(manager.stop("base"))
        await entered.wait()
        new = manager._job("base")
        release.set()
        assert (await new)["phase"] == "ready"
        receipt = await stop
    assert receipt["phase"] == "stopped" and receipt["instance_id"] is None
    assert receipt["desired_state"] == "stopped" and receipt["changed"]
    assert manager.runtime_status()["base"]["phase"] == "ready"


async def test_watch_settles_timeout_while_activation_waits_for_ready(manager):
    await manager.boot(("base",), agent_subject=None)
    other = manager._running["base"]
    entered, release, acknowledged = (asyncio.Event() for _ in range(3))
    request = {"invocation_id": "observed", "domain_id": other.domain_id}

    async def hook(key, action, args):
        if key == "child" and action == "ready":
            entered.set()
            await release.wait()
        return {}

    async def ack(item, decision):
        assert item == request and decision == "keep"
        acknowledged.set()

    manager._hook = hook
    manager.client.ack_policy.side_effect = ack
    async with asyncio.timeout(3):
        child = manager._job("child")
        await entered.wait()
        snapshot = await manager.client.process_snapshot()
        snapshot["policy_requests"].append(request)
        await manager._reconciliation._apply(snapshot)
        assert acknowledged.is_set() and not child.done()
        release.set()
        await child
        await manager.shutdown()


async def test_restart_after_monitor_retains_only_failed_root(manager):
    manager.client.register.side_effect = lambda *args: {"scheme_handles": {"api": "root"}}
    started = await manager.start("base")
    original = manager._running["base"]
    manager.client.close.side_effect = [TimeoutError("回收待核对"), None]
    terminal = await manager.client.kill(started["instance_id"])
    await manager._reconciliation._retire_exits({original.domain_id: terminal})
    assert manager._running["base"] is original
    assert "回收待核对" in manager.failed["base"]
    assert not manager._reconciliation.exits.pending
    replacement = await manager.start("base")
    assert replacement["instance_id"] != original.domain_id
    assert manager.client.close.await_count == 2
    manager.client.kill.assert_awaited_once()
    assert manager._running["base"].handles == {"api": "root"}
