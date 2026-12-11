# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import hashlib
import mmap
import os
import sys
from pathlib import Path

import pytest
from _mechanism.bootstrap import ENTRY_ENV, open_service_chain
from _mechanism.mocks.mapping import BULK_SIZE, WINDOW_BYTES
from test_shared_mapping import descriptors, maps, mount_mapping, pending

from ghrah_kernel.client import RemoteError
from ghrah_kernel.mapping import receive_descriptor
from ghrah_kernel.payloads import encode_payload

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd 容量测试")
_PATH = "/scheme/mapping/demo"
_MIB = 1 << 20


async def _wait_for_stat(host, field, expected):
    async with asyncio.timeout(2):
        while (await host.control.stats())[field] != expected:
            await asyncio.sleep(0.005)


def test_large_snapshot_is_immutable_and_releases_accounting():
    async def scenario():
        async with open_service_chain() as host:
            service = await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH)
            size = 64 * _MIB
            expected = hashlib.sha256()
            for _ in range(64):
                expected.update(b"O" * _MIB)
            async with caller.map_readonly(handle, "map", {}, capacity=size) as view:
                assert len(view.data) == size and view.data.readonly and view.eof
                assert hashlib.sha256(view.data).digest() == expected.digest()
                stats = await host.control.stats()
                assert stats["mapping_reserved_bytes"] == size and stats["mapping_delivered"] == 1
                assert stats["mapping_delivery_unknown"] == 0
                assert maps(service["pid"]) == 0
            assert (await host.control.stats())["mapping_reserved_bytes"] == 0
            assert maps(os.getpid()) == 0
            assert not descriptors(host.process.pid)
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_managed_reader_exit_clears_delivered_mapping_reservation():
    async def scenario():
        async with open_service_chain() as host:
            await mount_mapping(host)
            consumer = await host.start_service("mapping-consumer", "mapping")
            waiting = asyncio.create_task(
                host.control.call(
                    consumer["scheme_handles"]["mapping"],
                    "probe",
                    {"hold_mapping": _PATH},
                )
            )
            await _wait_for_stat(host, "mapping_delivered", 1)
            assert maps(consumer["pid"]) == 1
            await host.control.kill(consumer["domain_id"])
            with pytest.raises(RemoteError):
                await waiting
            await _wait_for_stat(host, "mapping_reserved_bytes", 0)
            handle = await host.observer.open(_PATH)
            async with host.observer.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES) as view:
                assert view.data[0] == ord("O")
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_descriptor_transferred_before_sdk_confirmation_keeps_its_charge():
    async def scenario():
        async with open_service_chain() as host:
            await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH)
            reply = await caller._request(
                "map",
                handle=handle,
                action="map",
                mapping_mode="snapshot",
                capacity=WINDOW_BYTES,
                payload=encode_payload({}),
            )
            fd = await receive_descriptor(reply.meta["data_offer"])
            try:
                await _wait_for_stat(host, "mapping_delivery_unknown", 1)
                reference = reply.meta["reference"]
                await caller.revoke({"type": "handle", "handle": handle})
                assert (await host.control.stats())["mapping_reserved_bytes"] == WINDOW_BYTES
                with pytest.raises(RemoteError) as denied:
                    await host.peer._request("map", release_mapping=reference)
                assert denied.value.code == "ACCESS_DENIED"
                with mmap.mmap(fd, WINDOW_BYTES, access=mmap.ACCESS_READ) as view:
                    assert view[0] == ord("O")
            finally:
                os.close(fd)
            assert (await caller._request("map", release_mapping=reference)).meta == {
                "released": True
            }
            assert (await host.control.stats())["mapping_reserved_bytes"] == 0
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_backpressure_wakes_on_release_and_revocation(monkeypatch):
    monkeypatch.setitem(ENTRY_ENV, "GHRAH_MAPPING_OBJECTS", "1")
    monkeypatch.setitem(ENTRY_ENV, "GHRAH_MAPPING_BYTES", str(WINDOW_BYTES))

    async def scenario():
        async with open_service_chain() as host:
            await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH)
            other = await host.peer.open(_PATH)

            async def read(handle):
                async with host.peer.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES) as view:
                    return view.data[0]

            async with caller.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES):
                waiting = asyncio.create_task(read(other))
                await _wait_for_stat(host, "mapping_waiters", 1)
                assert not waiting.done()
                assert (await host.control.stats())["mapping_delivered"] == 1
                await host.peer.revoke({"type": "handle", "handle": other})
                with pytest.raises(RemoteError) as error:
                    await waiting
                assert error.value.code == "REVOKED"
                other = await host.peer.open(_PATH)
                waiting = asyncio.create_task(read(other))
                await _wait_for_stat(host, "mapping_waiters", 1)
            assert await asyncio.wait_for(waiting, 2) == ord("O")

            async with caller.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES):
                waiting = asyncio.create_task(read(other))
                await _wait_for_stat(host, "mapping_waiters", 1)
                waiting.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiting
                await _wait_for_stat(host, "mapping_waiters", 0)
            assert (await host.control.stats())["mapping_reserved_bytes"] == 0
            with pytest.raises(RemoteError) as error:
                async with caller.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES + 1):
                    pytest.fail("超显式额度的快照被接纳")
            assert error.value.code == "MAPPING_QUOTA_EXCEEDED"
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_linux_address_space_failure_keeps_kernel_alive_and_clears_reservation():
    async def scenario():
        async with open_service_chain() as host:
            service = await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH)
            await caller.call(handle, "probe", {"address_space_headroom": 16 * _MIB})
            with pytest.raises(RemoteError) as error:
                async with caller.map_readonly(handle, "map", {}, capacity=64 * _MIB):
                    pytest.fail("大于 Provider 虚拟地址空间剩余量的映射成功")
            assert error.value.code == "MAPPING_RESOURCE_EXHAUSTED"
            assert (await host.control.stats())["mapping_reserved_bytes"] == 0
            assert not descriptors(host.process.pid) and maps(service["pid"]) == 0
            await caller.call(handle, "probe", {"address_space_headroom": None})
            async with caller.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES) as view:
                assert len(view.data) == WINDOW_BYTES
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_windows_validate_version_and_continue_beyond_32_bit_offsets():
    async def scenario():
        async with open_service_chain() as host:
            await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH + "/resume")
            offset = (1 << 32) - WINDOW_BYTES
            async with caller.map_windows(
                handle, "map", {}, capacity=WINDOW_BYTES, offset=offset
            ) as stream:
                first = await anext(stream)
                assert first.data == b"\xff" * WINDOW_BYTES and not first.eof
                last = await anext(stream)
                assert last.data == b"\0" * 17 and last.eof
                with pytest.raises(StopAsyncIteration):
                    await anext(stream)
            handle = await caller.open(_PATH + "/stream")
            async with caller.map_windows(
                handle, "map", {"drift": True}, capacity=WINDOW_BYTES
            ) as stream:
                await anext(stream)
                with pytest.raises(RemoteError) as error:
                    await anext(stream)
                assert error.value.code == "STALE_REFERENCE"
            handle = await caller.open(_PATH + "/empty")
            async with caller.map_windows(handle, "map", {}) as stream:
                empty = await anext(stream)
                assert not empty.data and empty.eof
                with pytest.raises(StopAsyncIteration):
                    await anext(stream)
            assert (await host.control.stats())["mapping_reserved_bytes"] == 0
        assert not host.final_report["errors"]

    asyncio.run(scenario())


@pytest.mark.skipif(
    os.getenv("GHRAH_MAPPING_CAPACITY_GATE") != "1", reason="规模门禁由受限内存环境运行"
)
def test_unknown_length_gib_under_linux_memory_limit():
    cgroup = Path("/sys/fs/cgroup") / Path(
        Path("/proc/self/cgroup").read_text().strip().split("::")[1]
    ).relative_to("/")
    assert int((cgroup / "memory.max").read_text()) <= 256 * _MIB
    assert (cgroup / "memory.swap.max").read_text().strip() == "0"

    async def scenario():
        async with open_service_chain() as host:
            await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH + "/bulk")
            digest = hashlib.sha256()
            expected = hashlib.sha256()
            size = 0
            count = 0
            capacity = caller.session["mapping_v2"]["window_bytes"]
            async with caller.map_windows(handle, "map", {}) as stream:
                async for view in stream:
                    length = min(capacity, BULK_SIZE - size)
                    assert len(view.data) == length
                    assert view.eof == (size + length == BULK_SIZE)
                    digest.update(view.data)
                    expected.update(bytes([size // WINDOW_BYTES % 256]) * length)
                    size += length
                    count += 1
                    if count % 32 == 1:
                        stats = await host.control.stats()
                        assert stats["mapping_reserved_bytes"] <= capacity
            assert size == BULK_SIZE and digest.digest() == expected.digest()
            await pending(host, 0)
            assert (await host.control.stats())["mapping_reserved_bytes"] == 0
            assert not descriptors(host.process.pid)
        peak = int((cgroup / "memory.peak").read_text())
        assert peak <= 256 * _MIB
        print(f"bytes={size} windows={count} max_window={capacity} cgroup_peak={peak}")

    asyncio.run(scenario())
