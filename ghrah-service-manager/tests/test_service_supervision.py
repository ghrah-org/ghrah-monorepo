# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
from types import SimpleNamespace

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord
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
        manager._running["registry"] = SimpleNamespace(domain_id="domain:1")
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
        manager._running["registry"] = SimpleNamespace(domain_id="domain:1")
        watch = asyncio.create_task(manager.watch())
        with pytest.raises(RemoteError) as caught:
            await asyncio.wait_for(watch, 1)
        assert caught.value.code == "CALL_FAILED"

    asyncio.run(scenario())
