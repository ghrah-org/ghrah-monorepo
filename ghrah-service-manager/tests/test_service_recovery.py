# SPDX-License-Identifier: Apache-2.0
"""验证启动期限、重试预算、作业归属与命令回包。"""

import asyncio
import json
import os
import signal
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_service_manager.agent_intents import open_agent_intents
from ghrah_service_manager.control import _reply
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.recovery import Recovery, StartPolicy
from ghrah_service_manager.services import ServiceManager
from test_startup import _service_command, read_event, read_result, service_manifest, start_init

recovery_manifest = service_manifest

_INJECT = """
import asyncio
from dataclasses import replace
import fixture_runtime
from ghrah_service_manager.recovery import StartPolicy
from ghrah_service_manager.services import ServiceManager

load = fixture_runtime.load_manifest
def configure(path):
    distribution = load(path)
    distribution.services["observer"] = replace(
        distribution.services["observer"],
        start_policy=StartPolicy(timeout_ms=750, delay_ms=500, max_attempts=2),
    )
    return distribution
fixture_runtime.load_manifest = configure

previous = ServiceManager._hook
first = True
async def wait_once(self, key, action, args, *instance):
    global first
    if first and key == "observer" and action == "ready":
        first = False
        await asyncio.Event().wait()
    return await previous(self, key, action, args, *instance)
ServiceManager._hook = wait_once
raise SystemExit(fixture_runtime.main())
"""


async def _status(path):
    data = await _service_command("ghrah-servicectl", path, "status")
    return data["result"]["observer"]


async def test_start_deadline_and_retry_budget(recovery_manifest, tmp_path):
    socket = tmp_path / "ctl.sock"
    async with start_init(recovery_manifest, inject=_INJECT, control=socket) as process:
        ready = await read_event(process)
        assert ready["event"] == "ready", ready
        observer = await _status(socket)
        assert observer["restart_attempts"] == 1
        assert observer["last_failure"] == "服务启动超时"
        os.kill(observer["pid"], signal.SIGKILL)
        async with asyncio.timeout(8):
            while True:
                current = await _status(socket)
                if current["phase"] == "ready" and current["pid"] != observer["pid"]:
                    break
                await asyncio.sleep(0.05)
        assert current["restart_attempts"] == 2
        os.kill(current["pid"], signal.SIGKILL)
        async with asyncio.timeout(8):
            while (failed := await _status(socket))["phase"] != "failed":
                await asyncio.sleep(0.05)
        assert failed["restart_attempts"] == 2 and failed["next_retry_in_ms"] is None
        assert failed["pid"] is None
        manual = await _service_command("ghrah-servicectl", socket, "start", "observer")
        assert manual["result"]["phase"] == "ready"
        assert manual["result"]["restart_attempts"] == 0
        process.terminate()
        await read_result(process, 0)


async def test_stop_cancels_observer_backoff(recovery_manifest, tmp_path):
    socket = tmp_path / "ctl.sock"
    inject = _INJECT.replace("delay_ms=500", "delay_ms=1000").replace(
        "first = True", "first = False"
    )
    async with start_init(recovery_manifest, inject=inject, control=socket) as process:
        assert (await read_event(process))["event"] == "ready"
        os.kill((await _status(socket))["pid"], signal.SIGKILL)
        async with asyncio.timeout(8):
            while (await _status(socket))["phase"] != "restart_wait":
                await asyncio.sleep(0.05)
        await _service_command("ghrah-servicectl", socket, "stop", "observer")
        await asyncio.sleep(1.1)
        stopped = await _status(socket)
        assert (stopped["phase"], stopped["pid"], stopped["next_retry_in_ms"]) == (
            "stopped",
            None,
            None,
        )
        process.terminate()
        await read_result(process, 0)


@pytest.fixture
def manager():
    client = AsyncMock()
    domains = {}

    def spawn(key, kind, *, spawn_key, **kwargs):
        pid = len(domains) + 1
        domain = {
            "domain_id": f"d{pid}",
            "pid": pid,
            "reaped": False,
            "service_key": key,
            "spawn_key": spawn_key,
        }
        domains[domain["domain_id"]] = domain
        return domain

    client.spawn.side_effect = spawn
    client.register.return_value = {"scheme_handles": {}}
    client.kill.side_effect = lambda reference: {
        **domains[reference],
        "reaped": True,
        "exit_code": 0,
    }
    client.process_snapshot.return_value = {"domains": [], "policy_requests": []}
    service = Service(
        SimpleNamespace(kind="worker", key="worker"),
        (),
        [],
        (),
        start_policy=StartPolicy(delay_ms=60000, max_attempts=1),
    )
    return ServiceManager(client, {"worker": service})


@pytest.fixture
def waiting(manager, monkeypatch):
    entered = asyncio.Event()
    original = Recovery.backoff

    async def observe(self, policy):
        entered.set()
        return await original(self, policy)

    monkeypatch.setattr(Recovery, "backoff", observe)
    manager.client.register.side_effect = [TimeoutError("first"), {"scheme_handles": {}}]
    return entered


@pytest.mark.parametrize("protocol", [False, True])
async def test_stop_and_immediately_restart(manager, waiting, protocol):
    async def command(action):
        if not protocol:
            return await getattr(manager, action)("worker")
        payload = json.dumps({"action": action, "version": 2, "service": "worker"}).encode()
        reply = json.loads(await _reply(manager, payload))
        assert reply["version"] == 2
        if not reply["ok"]:
            raise RuntimeError(reply["error"])
        return reply["result"]

    async with asyncio.timeout(3):
        first = asyncio.create_task(command("start"))
        await waiting.wait()
        assert manager.runtime_status()["worker"]["phase"] == "restart_wait"
        manager.client.kill.assert_awaited_once_with("d1")
        stopped = await command("stop")
        second = await command("start")
        with pytest.raises(RuntimeError, match="first|已取消"):
            await first
    assert stopped["phase"] == "stopped" and stopped["next_retry_in_ms"] is None
    assert second["phase"] == "ready" and second["instance_id"] == "d2"
    assert second["restart_attempts"] == 0 and second["last_failure"] is None
    assert len({call.kwargs["spawn_key"] for call in manager.client.spawn.await_args_list}) == 2


async def test_late_backoff_cannot_remove_replacement(manager, monkeypatch):
    entered, release, registering, ready = (asyncio.Event() for _ in range(4))

    async def late(self, policy):
        entered.set()
        await release.wait()
        return True

    async def register(domain, *args):
        if domain == "d1":
            raise TimeoutError("first")
        registering.set()
        await ready.wait()
        return {"scheme_handles": {}}

    monkeypatch.setattr(Recovery, "backoff", late)
    manager.client.register.side_effect = register
    async with asyncio.timeout(3):
        first = asyncio.create_task(manager.start("worker"))
        await entered.wait()
        await manager.stop("worker")
        replacement = manager._job("worker")
        await registering.wait()
        release.set()
        with pytest.raises(RuntimeError, match="已取消"):
            await first
        assert manager._job("worker") is replacement
        ready.set()
        assert (await replacement)["instance_id"] == "d2"
    assert manager.client.spawn.await_count == 2


@pytest.mark.parametrize("shutdown", [False, True])
async def test_cancel_before_backoff_is_installed(manager, shutdown):
    manager._desired["worker"] = "running"
    job = manager._job("worker", recovering=True)
    async with asyncio.timeout(3):
        if shutdown:
            await manager.shutdown()
        else:
            await manager.stop("worker")
        with pytest.raises((ValueError, RuntimeError), match="已取消|关闭"):
            await job
    assert manager.runtime_status()["worker"]["next_retry_in_ms"] is None
    manager.client.spawn.assert_not_awaited()


async def test_shutdown_wakes_pending_restart(manager, waiting):
    async with asyncio.timeout(3):
        first = asyncio.create_task(manager.start("worker"))
        await waiting.wait()
        await manager.shutdown()
        with pytest.raises(RuntimeError, match="first|已取消"):
            await first
    assert manager.runtime_status()["worker"]["next_retry_in_ms"] is None
    manager.client.spawn.assert_awaited_once()


async def test_cancelled_waiter_leaves_one_shared_start(manager):
    entered = asyncio.Event()
    ready = asyncio.Event()

    async def register(*args):
        entered.set()
        await ready.wait()
        return {"scheme_handles": {}}

    manager.client.register.side_effect = register
    async with asyncio.timeout(3):
        first = asyncio.create_task(manager.start("worker"))
        await entered.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(manager.start("worker"))
        third = asyncio.create_task(manager.start("worker"))
        ready.set()
        one, two = await asyncio.gather(second, third)
    assert one == two and one["changed"]
    one["details"]["edited"] = True
    assert not two["details"]
    manager.client.spawn.assert_awaited_once()


async def test_late_activation_cannot_commit_ready_after_stop(manager):
    entered = asyncio.Event()

    async def slow_register(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return {"scheme_handles": {}}

    manager.client.register.side_effect = slow_register
    manager._hook = AsyncMock(return_value={})
    async with asyncio.timeout(3):
        first = asyncio.create_task(manager.start("worker"))
        await entered.wait()
        assert (await manager.stop("worker"))["phase"] == "stopped"
        with pytest.raises(RuntimeError, match="已取消"):
            await first
        manager._hook.assert_not_awaited()
        manager.client.register.side_effect = None
        assert (await manager.start("worker"))["instance_id"] == "d2"
    manager.client.kill.assert_awaited_once_with("d1")


def test_recovery_budget_resets_only_after_stable_run(monkeypatch):
    clock = SimpleNamespace(time=lambda: 5)
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: clock)
    recovery = Recovery(attempts=2, ready_at=4.5)
    policy = StartPolicy(reset_after_ms=1000)
    recovery.mark_failure(policy, "short")
    assert recovery.attempts == 2
    recovery.ready_at = 4
    recovery.mark_failure(policy, "stable")
    assert recovery.attempts == 0


async def test_stop_before_first_spawn_invalidates_queued_job(manager):
    old = manager._job("worker")
    await manager.stop("worker")
    new = manager._job("worker")
    assert new is not old
    with pytest.raises(RuntimeError, match="已取消"):
        await old
    assert (await new)["instance_id"] == "d1"
    manager.client.spawn.assert_awaited_once()


async def test_service_command_and_query_results_are_independent(manager):
    worker = replace(manager.services["worker"], observer_target="observer")
    manager = ServiceManager(manager.client, {"worker": worker})
    manager._hook = AsyncMock(return_value={"instance_id": "original", "nested": [{"n": 1}]})
    started = await manager.start("worker")
    legacy = await manager.enable("worker")
    assert set(legacy) == {"phase", "instance_id", "pid", "details", "error"}
    assert not (await manager.enable("worker", modern=True))["changed"]
    snapshot = await manager.snapshot()
    assert snapshot.count == 1
    for result in (
        started,
        legacy,
        snapshot.services["worker"],
        manager.runtime_status()["worker"],
    ):
        result["instance_id"] = "edited"
        result["details"]["instance_id"] = "edited"
        result["details"]["nested"][0]["n"] = 2
        if "observer_publication" in result:
            result["observer_publication"]["target"] = "edited"
    status = manager.runtime_status()["worker"]
    assert status["instance_id"] == "original"
    assert status["details"] == {"instance_id": "original", "nested": [{"n": 1}]}
    assert status["observer_publication"]["target"] == "observer"
    stopped = await manager.stop("worker")
    assert stopped["phase"] == "stopped" and stopped["changed"]
    stopped["details"]["edited"] = True
    stopped["observer_publication"]["phase"] = "edited"
    status = manager.runtime_status()["worker"]
    assert not status["details"] and status["observer_publication"]["phase"] == "waiting"
    legacy = await manager.disable("worker")
    assert legacy["phase"] == "disabled" and "changed" not in legacy
    assert not (await manager.disable("worker", modern=True))["changed"]


async def test_agent_results_do_not_change_admission_or_withdrawal(manager, tmp_path):
    host = manager.services["worker"]
    template = replace(host, dependencies=("host",))
    identity = {"agent_id": "a" * 32, "project_id": "b" * 32}
    calls = {}

    async def hook(key, action, arguments):
        if action == "ready":
            return {**arguments, "config_revision": 4, "data": {"value": 1}}
        calls[action] = arguments
        return {}

    with open_agent_intents(tmp_path) as intents:
        manager = ServiceManager(
            manager.client, {"host": host, "template": template}, "template", intents
        )
        manager._hook = hook
        await manager.start("host")
        request = identity.copy()
        result = await manager.project_agent("start", request)
        request["project_id"] = "c" * 32
        original = result["instance_id"]
        for item in (result, await manager.project_agent("status", identity)):
            item["details"]["instance_id"] = "edited"
            item["details"]["config_revision"] = 8
            item["details"]["data"].clear()
        current = await manager.project_agent("status", identity)
        assert current["instance_id"] == calls["admit"]["instance_id"] == original
        assert current["details"]["config_revision"] == calls["admit"]["config_revision"] == 4
        assert current["details"]["data"] == {"value": 1}
        page = manager.project_agent_statuses(identity["project_id"], [identity["agent_id"]])
        assert page[identity["agent_id"]] == {
            "phase": "ready",
            "desired_state": "running",
            "recovery": None,
        }
        assert set(manager.runtime_status()) == {"host"}
        stopped = await manager.project_agent("stop", identity)
        assert stopped["changed"] and stopped["phase"] == "disabled"
        assert calls["withdraw"] == {**identity, "domain_id": "d2", "instance_id": original}
        assert not intents.running()


async def test_restore_preserves_other_projects_after_paused_or_failed_start(manager, tmp_path):
    identities = [{"project_id": digit * 32, "agent_id": digit * 32} for digit in "123"]

    async def hook(key, action, args):
        if action == "check_agent_start":
            if args == identities[0]:
                return {"recovery": "pause"}
            if args == identities[1]:
                return {"recovery": "drop"}
            return {"allowed": True}
        if action == "ready":
            raise RuntimeError("启动失败")
        return {}

    with open_agent_intents(tmp_path) as intents:
        for identity in identities:
            intents.set_running(identity, True)
        manager = ServiceManager(manager.client, manager.services, "worker", intents)
        manager._hook = hook
        await manager._restore_agents("subject")
        paused, dropped, failed = [
            await manager.project_agent("status", identity) for identity in identities
        ]
        assert paused["recovery"] == "pause" and dropped["recovery"] == "drop"
        assert failed["error"] == "启动失败" and failed["desired_state"] == "running"
        await manager.shutdown()
    with open_agent_intents(tmp_path) as reopened:
        assert reopened.running() == identities


async def test_slow_ready_does_not_block_unrelated_stop(manager):
    entered, release = asyncio.Event(), asyncio.Event()
    manager.services["slow"] = manager.services["worker"]
    await manager.start("worker")

    async def hook(key, action, args):
        if key == "slow" and action == "ready":
            entered.set()
            await release.wait()
        return {}

    manager._hook = hook
    slow = asyncio.create_task(manager.start("slow"))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            stopped = await manager.stop("worker")
            assert stopped["phase"] == "stopped"
            manager.client.kill.assert_awaited_once_with("d1")
            assert (await manager.snapshot()).services["slow"]["phase"] == "starting"
            assert not slow.done()
    finally:
        release.set()
        await slow
    await manager.stop("slow")
