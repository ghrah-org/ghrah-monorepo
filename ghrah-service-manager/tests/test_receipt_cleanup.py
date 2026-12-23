# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""在同一管理会话内验证迟到回执、接纳拒绝和退出重试的资源归属。"""

import asyncio
import os
from pathlib import Path

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord, decode_envelope
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.services import ServiceManager

pytestmark = pytest.mark.skipif(os.name == "nt", reason="机制夹具使用 POSIX 文件描述符")


@pytest.fixture
async def control(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ghrah-kernel/tests"))
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog

    service = Service(
        mechanism_catalog().select("ability", "ability"), (), SERVICE_SCHEMES["ability"], ()
    )
    async with open_service_chain(assemble=False, exit_ack=True) as host:
        manager = ServiceManager(host.control, {"worker": service})
        await manager.boot((), agent_subject=None)
        yield manager
        await manager.shutdown()
    assert host.control.shutdown_report["clean"]


async def _settle(manager, baseline):
    client = manager.client
    async with asyncio.timeout(5):
        while True:
            await manager._reconciliation._apply(await client.process_snapshot())
            stats = await client.stats()
            if all(
                stats[key] == baseline[key]
                for key in (
                    "handles",
                    "schemes",
                    "objects",
                    "domain_records",
                    "reference_records",
                    "domains_live",
                    "domains_unconfirmed",
                    "invocations",
                )
            ):
                return
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("field", ["scheme_handles", "invocation_id"])
async def test_cancel_after_commit_before_delivery(control, monkeypatch, field):
    client = control.client
    receive = client.rpc.endpoint.receive
    gate = None

    async def delayed():
        data = await receive()
        if gate and field in decode_envelope(data).meta:
            arrived, release = gate
            arrived.set()
            await release.wait()
        return data

    monkeypatch.setattr(client.rpc.endpoint, "receive", delayed)
    baseline = await client.stats()
    registering = field == "scheme_handles"
    for _ in range(65):
        arrived, release = gate = asyncio.Event(), asyncio.Event()
        operation = (
            control.start("worker")
            if registering
            else client.call(client.session["time_handle"], "now", {})
        )
        task = asyncio.create_task(operation)
        try:
            async with asyncio.timeout(8):
                await arrived.wait()
                if registering:
                    stop = asyncio.create_task(control.stop("worker"))
                    work = control._graph.reservations["worker"]
                    while not work.operation.done():
                        await asyncio.sleep(0)
                else:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
        finally:
            gate = None
            release.set()
        if registering:
            start_result, result = await asyncio.gather(task, stop, return_exceptions=True)
            assert isinstance(start_result, BaseException)
            assert result["phase"] == "stopped"
        await _settle(control, baseline)
    await control.start("worker")
    await control.stop("worker")
    await _settle(control, baseline)


async def test_rejected_before_dispatch_leaves_no_pending_launch(control):
    client = control.client
    refs = [await client.invoke(client.session["time_handle"], "now", {}) for _ in range(64)]
    try:
        for ref in refs:
            await client.wait(ref)
        with pytest.raises(RemoteError) as failure:
            await control.start("worker")
        assert failure.value.code == "QUOTA_EXCEEDED"
    finally:
        for ref in refs:
            await client.close(ref)
    assert not control._reconciliation.pending
    assert not (await client.process_snapshot())["domains"]
    await control.start("worker")
    await control.stop("worker")


@pytest.mark.parametrize("fault", ["drain", "close"])
async def test_stop_retries_only_outstanding_cleanup(control, monkeypatch, fault):
    client = control.client
    baseline = await client.stats()
    await control.start("worker")
    instance = control._running["worker"]
    first = next(iter(instance.handles.values()))
    drain, close = client.drain, client.close

    async def fail_drain(*args, **kwargs):
        await drain(*args, **kwargs)
        raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "排空回执丢失"))

    async def fail_close(ref):
        if ref == first:
            raise RemoteError(ErrorRecord("PROVIDER_UNAVAILABLE", "关闭失败"))
        return await close(ref)

    with monkeypatch.context() as patch:
        patch.setattr(client, fault, fail_drain if fault == "drain" else fail_close)
        with pytest.raises(RuntimeError, match="排空回执丢失|关闭失败"):
            await control.stop("worker")
    if fault == "close":
        assert control._running["worker"] is instance
        assert list(instance.handles.values()) == [first]
        assert not control._reconciliation.exits.pending
    else:
        assert control._reconciliation.exits.pending
    assert (await control.stop("worker"))["phase"] == "stopped"
    await _settle(control, baseline)
    assert (await client.stats())["domains_confirmed"] == 1
