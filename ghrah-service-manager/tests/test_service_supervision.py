# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.protocol import ErrorRecord
from ghrah_kernel.wire import MAX_MESSAGE_BYTES
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.services import ServiceManager


class SnapshotClient:
    """按脚本让快照等待超时，其余时间返回空服务图。"""

    def __init__(self, stalls: int, code: str = "WAIT_TIMEOUT") -> None:
        self.stalls = stalls
        self.code = code
        self.snapshots = 0

    async def wait_supervision(self, *, timeout_ms: int) -> None:
        await asyncio.sleep(0.01)

    async def process_snapshot(self) -> dict:
        self.snapshots += 1
        if self.stalls:
            self.stalls -= 1
            raise RemoteError(ErrorRecord(self.code, "仅等待超时，调用未被取消"))
        return {"domains": [], "policy_requests": []}


def test_watch_skips_transient_snapshot_timeouts():
    async def scenario():
        client = SnapshotClient(3)
        manager = ServiceManager(client, {}, names="names")
        manager._graph.running["registry"] = SimpleNamespace(domain_id="domain:1")
        watch = asyncio.create_task(manager.watch())
        try:
            await asyncio.sleep(0.2)
            assert not watch.done()
            assert client.snapshots >= 3
        finally:
            manager._closing = True
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)

    asyncio.run(scenario())


def test_watch_still_fails_on_other_control_faults():
    async def scenario():
        client = SnapshotClient(1, code="CALL_FAILED")
        manager = ServiceManager(client, {}, names="names")
        manager._graph.running["registry"] = SimpleNamespace(domain_id="domain:1")
        watch = asyncio.create_task(manager.watch())
        with pytest.raises(RemoteError) as caught:
            await asyncio.wait_for(watch, 1)
        assert caught.value.code == "CALL_FAILED"

    asyncio.run(scenario())


@pytest.mark.skipif(os.name == "nt", reason="机制夹具使用 POSIX 文件描述符")
async def test_watch_survives_history_larger_than_a_frame(monkeypatch):
    """常驻域跨越多轮真实启停，最后的意外退出仍须由监督发现。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ghrah-kernel/tests"))
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog

    service = Service(
        mechanism_catalog().select("ability", "ability"), (), SERVICE_SCHEMES["ability"], ()
    )
    # 用较长服务名减少实际派生次数。保留足够空间给关机摘要中的前 32 个域。
    rotating = "worker-" + "x" * 1100
    async with open_service_chain(assemble=False) as host:
        client = host.control
        manager = ServiceManager(client, {"stable": service, rotating: service})
        await manager.boot(("stable",), agent_subject=None)
        stable = manager._running["stable"].domain_id
        watch = asyncio.create_task(manager.watch())
        try:
            for _ in range(50):
                assert (await manager.start(rotating))["phase"] == "ready"
                assert (await manager.stop(rotating))["phase"] == "stopped"
            snapshot = await client.process_snapshot()
            assert len(encode_payload(snapshot)) > MAX_MESSAGE_BYTES
            assert [d["domain_id"] for d in snapshot["domains"] if not d["reaped"]] == [stable]
            assert sum(d["reaped"] for d in snapshot["domains"]) == 50
            await client.kill(stable)
            async with asyncio.timeout(5):
                while "stable" in manager._running:
                    assert not watch.done()
                    await asyncio.sleep(0.01)
            assert "stable" in manager.failed
            await manager.start("stable")
            await manager.start(rotating)
            assert await manager.shutdown() == [rotating, "stable"]
            await asyncio.wait_for(watch, 2)
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
    assert host.process.returncode == 0
    assert host.control.shutdown_report["clean"]
    assert host.control.shutdown_report["domain_count"] == 53
    assert not host.final_report["errors"]
    assert not host.final_report["unhandled_policy"]


@pytest.mark.skipif(os.name == "nt", reason="机制夹具使用 POSIX 文件描述符")
async def test_manager_confirms_only_cleaned_domains_even_without_notifications(monkeypatch):
    """监督快照仅留下未确认的外部域和当前实例，关闭仍计入历次启动。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ghrah-kernel/tests"))
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog

    service = Service(
        mechanism_catalog().select("ability", "ability"), (), SERVICE_SCHEMES["ability"], ()
    )
    async with open_service_chain(assemble=False, exit_ack=True) as host:
        client = host.control
        assert client.exit_ack_enabled
        foreign = await client.spawn("other", "ability", spawn_key="unconfirmed")
        await client.kill(foreign["domain_id"])
        manager = ServiceManager(client, {"worker": service})
        await manager.boot(("worker",), agent_subject=None)

        async def missing_event(**kwargs):
            await asyncio.sleep(0.01)
            raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "无通知"))

        monkeypatch.setattr(client, "wait_supervision", missing_event)
        watch = asyncio.create_task(manager.watch())
        try:
            for _ in range(4):
                await manager.stop("worker")
                await manager.start("worker")
            async with asyncio.timeout(5):
                while (await client.stats())["domains_confirmed"] < 4:
                    assert not watch.done()
                    await asyncio.sleep(0.01)
            expected = {foreign["domain_id"], manager._running["worker"].domain_id}
            assert {
                d["domain_id"] for d in (await client.process_snapshot())["domains"]
            } == expected
            assert await manager.shutdown() == ["worker"]
            await asyncio.wait_for(watch, 2)
            assert [d["domain_id"] for d in (await client.process_snapshot())["domains"]] == [
                foreign["domain_id"]
            ]
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
    report = host.control.shutdown_report
    assert report["clean"] and report["domain_count"] == 6
    assert report["stats"]["domains_confirmed"] == 5
    assert report["stats"]["domains_unconfirmed"] == 1


@pytest.mark.skipif(os.name == "nt", reason="机制夹具使用 POSIX 文件描述符")
async def test_independent_domain_reaped_before_slow_ready_returns(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ghrah-kernel/tests"))
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog

    service = Service(
        mechanism_catalog().select("ability", "ability"), (), SERVICE_SCHEMES["ability"], ()
    )
    entered, release = asyncio.Event(), asyncio.Event()
    async with open_service_chain(assemble=False, exit_ack=True) as host:
        manager = ServiceManager(host.control, {"slow": service, "other": service})
        await manager.boot(("other",), agent_subject=None)
        other = manager._running["other"].domain_id
        original = manager._hook

        async def hook(key, action, args):
            if key == "slow" and action == "ready":
                entered.set()
                await release.wait()
            return await original(key, action, args)

        manager._hook = hook
        slow = asyncio.create_task(manager.start("slow"))
        try:
            async with asyncio.timeout(4):
                await entered.wait()
                assert (await manager.stop("other"))["phase"] == "stopped"
                assert (await host.control.status(other))["reaped"]
                assert not slow.done()
        finally:
            release.set()
            await slow
            await manager.shutdown()
    assert host.control.shutdown_report["clean"]
    assert host.control.shutdown_report["domain_count"] == 2
