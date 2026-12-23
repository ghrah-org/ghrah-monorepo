# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""真实 Init、Kernel 和业务进程退出时，操作失败和每层清理各自保留证据。"""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_service_manager import runtime
from ghrah_service_manager.services import ServiceManager
from test_startup import (
    _assert_reaped,
    read_event,
    read_result,
    start_init,
)
from test_startup import (
    service_manifest as service_manifest,
)


@pytest.mark.skipif(os.name == "nt", reason="进程夹具使用 POSIX 信号和 Unix 套接字")
@pytest.mark.parametrize(
    "fault,phase,expected",
    [
        ("withdraw", "shutdown", ["withdraw failed", "clean=true", "children_reaped=true"]),
        ("reject", "shutdown", ["withdraw failed", "shutdown 需要", "children_reaped=true"]),
        ("both", "shutdown", ["withdraw failed", "clean=false", "unfinished worker"]),
        ("boot", "startup", ["boot failed", "withdraw failed", "lost shutdown reply"]),
        ("monitor", "running", ["monitor failed", "withdraw failed", "clean=false"]),
        ("drain", "shutdown", ["mapping failed", "withdraw failed", "clean=true"]),
        ("disconnect", "running", ["控制连接", "children_reaped=true"]),
    ],
)
async def test_terminal_event_preserves_each_failure(
    service_manifest, tmp_path, fault, phase, expected
):
    # 真实的关机调用照常进行。只在接收端损坏或丢弃回执，另由 PID 检查物理回收。
    trigger = tmp_path / "trigger"
    socket = tmp_path / "control"
    inject = f"""
import asyncio
from pathlib import Path
from fixture_runtime import main
from ghrah_kernel.kernel_client import KernelClient
from ghrah_service_manager import retirement, runtime
from ghrah_service_manager.services import ServiceManager

fault = {fault!r}
trigger = Path({str(trigger)!r})
boot = ServiceManager.boot
withdraw = retirement._withdraw_paths
shutdown = KernelClient.shutdown

async def fail_boot(self, *args, **kwargs):
    await boot(self, *args, **kwargs)
    raise ValueError("boot failed")

async def observe(self):
    while not trigger.exists():
        await asyncio.sleep(0.01)
    if fault == "monitor":
        raise LookupError("monitor failed")
    await self.client.aclose()
    await asyncio.Event().wait()

async def fail_withdraw(manager, instance):
    if instance.launch.service == "observer":
        raise ValueError("withdraw failed")
    return await withdraw(manager, instance)

async def report(self, **kwargs):
    if fault == "reject":
        return await shutdown(self, mode="invalid", **kwargs)
    result = await shutdown(self, **kwargs)
    if fault == "boot":
        raise TimeoutError("lost shutdown reply")
    if fault in ("both", "monitor"):
        return {{**result, "clean": False, "unfinished": [{{"error":"unfinished worker"}}]}}
    return result

async def fail_mapping(client):
    raise RuntimeError("mapping failed")

if fault == "boot":
    ServiceManager.boot = fail_boot
if fault in ("monitor", "disconnect"):
    ServiceManager.watch = observe
if fault == "drain":
    runtime._drain_mapping = fail_mapping
if fault != "disconnect":
    retirement._withdraw_paths = fail_withdraw
KernelClient.shutdown = report
raise SystemExit(main())
"""
    async with start_init(service_manifest, inject=inject, control=socket) as process:
        pids = []
        if fault != "boot":
            ready = await read_event(process)
            assert ready["event"] == "ready"
            pids = [item["pid"] for item in ready["services"].values()]
            if fault in ("monitor", "disconnect"):
                trigger.touch()
            else:
                process.terminate()
        [event] = await read_result(process, 1)
        assert set(event) == {"event", "phase", "error", "kernel_pid", "kernel_exit_code"}
        assert event["event"] == "failed" and event["phase"] == phase
        assert event["kernel_exit_code"] == 0
        assert not socket.exists()
        _assert_reaped([event["kernel_pid"], *pids])
        for message in expected:
            assert message in event["error"], event


def kernel():
    client = AsyncMock()
    client.session = {}
    client.shutdown.return_value = {
        "clean": True,
        "children_reaped": True,
        "domain_count": 0,
        "stats": {"domains_live": 0},
        "unfinished": [],
    }
    return client, SimpleNamespace(wait=AsyncMock(return_value=0), returncode=None)


async def test_no_new_work_during_mapping_drain(monkeypatch):
    client, process = kernel()
    manager = ServiceManager(client, {})
    client.process_snapshot.return_value = {"policy_requests": [], "domains": []}

    async def inspect(_):
        assert manager._closing
        with pytest.raises(ValueError, match="正在关闭"):
            await manager.start("late")

    monkeypatch.setattr(runtime, "_drain_mapping", inspect)
    assert await runtime._close_system(manager, client, process) == ([], 0)
    client.spawn.assert_not_awaited()


@pytest.mark.parametrize(
    "code,change",
    [
        (9, {}),
        (0, {"children_reaped": False}),
        (0, {"stats": {"domains_live": 1}}),
        (0, {"stats": {}}),
        (0, {"unfinished": [{"domain_id": "d1"}]}),
        (0, {"clean": 1}),
        (0, {"clean": False}),
    ],
)
async def test_process_and_receipt_must_both_confirm_shutdown(code, change):
    client, process = kernel()
    client.shutdown.return_value.update(change)
    process.wait.return_value = code
    manager = ServiceManager(client, {})
    client.process_snapshot.return_value = {"policy_requests": [], "domains": []}
    with pytest.raises(RuntimeError, match="内核"):
        await runtime._close_system(manager, client, process)
    process.wait.assert_awaited_once()


async def test_manager_exception_does_not_mask_kernel_failure():
    client, process = kernel()
    manager = ServiceManager(client, {})
    manager.shutdown = AsyncMock(side_effect=TimeoutError())
    client.shutdown.side_effect = ConnectionError("lost reply")
    with pytest.raises(RuntimeError) as error:
        await runtime._close_system(manager, client, process)
    assert "TimeoutError" in str(error.value) and "lost reply" in str(error.value)
    client.shutdown.assert_awaited_once()


async def test_monitor_finishes_committed_policy_before_cancellation():
    client, _ = kernel()
    manager = ServiceManager(client, {})
    applied = asyncio.Event()
    entered = asyncio.Event()

    async def watch():
        async with manager._reconciliation.applying:
            entered.set()
            while not manager._closing:
                await asyncio.sleep(0)
            applied.set()
        await asyncio.Event().wait()

    monitor = asyncio.create_task(watch())
    await entered.wait()
    await runtime._end_monitor(manager, monitor)
    assert applied.is_set() and monitor.cancelled()


async def test_signal_does_not_hide_simultaneous_boot_error():
    stop = asyncio.Event()

    async def boot():
        stop.set()
        raise ValueError("boot rejected")

    process = SimpleNamespace(wait=asyncio.Event().wait, returncode=None)
    with pytest.raises(ValueError, match="boot rejected"):
        await runtime._wait_for_stop(
            stop, asyncio.Event(), process, None, boot=asyncio.create_task(boot())
        )


async def test_disconnect_ends_local_spawn_and_activation_without_remote_retry():
    from ghrah_service_manager.manifest import Service

    client, _ = kernel()
    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    client.spawn.side_effect = blocked
    service = Service(SimpleNamespace(key="worker", kind="worker"), (), [], ())
    manager = ServiceManager(client, {"worker": service})
    start = manager._job("worker")
    async with asyncio.timeout(2):
        await entered.wait()
        await manager.shutdown(disconnected=True)
    assert start.done()
    assert not manager._graph.reservations and not manager._intents
    assert manager._reconciliation.pending["worker"].request.cancelled()
    client.process_snapshot.assert_not_awaited()
    client.kill.assert_not_awaited()


@pytest.mark.parametrize("failure", [False, True, "stop", "shutdown", "host-reaped"])
async def test_publishers_withdraw_before_host_exit_and_only_cleaned_domains_ack(failure):
    from ghrah_service_manager.manifest import Service

    client, _ = kernel()
    events = []
    domains = {}
    client.exit_ack_enabled = True
    client.session = {"proc_handle": "proc"}

    def spawn(key, kind, *, spawn_key, **kwargs):
        domains[key] = dict(
            domain_id=key,
            service_key=key,
            spawn_key=spawn_key,
            state="ready",
            reaped=False,
            exit_code=None,
            pid=1,
        )
        return domains[key].copy()

    def kill(key):
        events.append(("kill", key))
        domains[key].update(reaped=True, state="stopped", exit_code=0)
        return domains[key].copy()

    def call(handle, action, args):
        if action == "ack_exit":
            events.append((action, args["domain_id"]))
            return {**args, "confirmed": True}
        if action in ("admit_executor", "withdraw_executor"):
            events.append((action, args.copy()))
            if failure and action == "withdraw_executor":
                raise ValueError("withdraw rejected")
        return {"changed": True, "revision": 0}

    client.spawn.side_effect = spawn
    client.kill.side_effect = kill
    client.process_snapshot.side_effect = lambda: {
        "policy_requests": [],
        "domains": list(domains.values()),
    }
    client.register.return_value = {"scheme_handles": {"api": "local"}}
    client.call.side_effect = call

    def service(key, actions, target=None):
        api = {"name": "api", "contract": "ghrah.service-lifecycle/v1", "actions": actions}
        return Service(
            SimpleNamespace(key=key, kind="service"), (), [api], (), executor_target=target
        )

    manager = ServiceManager(
        client,
        {
            "host": service("host", ["admit_executor", "withdraw_executor"]),
            "worker": service("worker", ["publish_executor"], "host"),
        },
    )
    await manager.boot(("worker", "host"), agent_subject=None)
    if failure == "host-reaped":
        domains["host"].update(reaped=True, state="failed", exit_code=-9)
        await manager.shutdown()
        assert not any(action == "withdraw_executor" for action, _ in events)
        assert ("kill", "worker") in events
        assert ("ack_exit", "worker") in events
        assert ("ack_exit", "host") in events
        assert not manager._running
        return
    if failure in ("stop", "shutdown"):
        retry = failure
        publisher = manager._running["worker"]
        with pytest.raises(RuntimeError, match="withdraw rejected"):
            await manager.stop("worker")
        assert manager._running["worker"] is publisher
        assert not manager._reconciliation.exits.pending
        failure = False
        if retry == "stop":
            await manager.stop("worker")
        await manager.shutdown()
        admission = events[0][1]
        assert [args for name, args in events if name == "withdraw_executor"] == [
            admission,
            admission,
        ]
        assert events.count(("kill", "worker")) == events.count(("ack_exit", "worker")) == 1
        assert not manager._running
        return
    if failure:
        with pytest.raises(RuntimeError, match="withdraw rejected"):
            await manager.shutdown()
    else:
        assert await manager.shutdown() == ["host", "worker"]
    admission = events[0][1]
    assert admission["domain_id"] == "worker"
    assert events[:4] == [
        ("admit_executor", admission),
        ("withdraw_executor", admission),
        ("kill", "host"),
        ("kill", "worker"),
    ]
    assert events[4:] == [("ack_exit", "host")] + ([] if failure else [("ack_exit", "worker")])
    assert not manager._publications._executors._tasks and not manager._running


async def test_cancel_during_manager_shutdown_still_waits_for_kernel():
    client, process = kernel()
    manager = ServiceManager(client, {})
    entered = asyncio.Event()

    async def blocked():
        entered.set()
        await asyncio.Event().wait()

    manager.shutdown = blocked
    async with asyncio.timeout(2):
        closing = asyncio.create_task(runtime._close_system(manager, client, process))
        await entered.wait()
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
    client.shutdown.assert_awaited_once_with(domain_order=[])
    process.wait.assert_awaited_once()


@pytest.mark.skipif(os.name == "nt", reason="通过 POSIX 进程标识确认回收")
async def test_cancel_running_system_waits_for_children_before_propagating(
    service_manifest, monkeypatch
):
    from fixture_manifest import load_manifest

    ready = asyncio.Event()
    events = []

    def receive(event, **details):
        events.append((event, details))
        ready.set()

    monkeypatch.setattr(runtime, "emit", receive)
    async with asyncio.timeout(10):
        system = asyncio.create_task(
            runtime.run_system(load_manifest(service_manifest), asyncio.Event())
        )
        await ready.wait()
        system.cancel()
        with pytest.raises(asyncio.CancelledError):
            await system
    [(event, details)] = events
    assert event == "ready"
    _assert_reaped([details["kernel_pid"], *(item["pid"] for item in details["services"].values())])
