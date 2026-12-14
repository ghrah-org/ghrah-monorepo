# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import errno
import hashlib
import mmap
import os
import sys
from pathlib import Path

import pytest
from _mechanism.bootstrap import open_service_chain
from _mechanism.mocks.mapping import WINDOW_BYTES

from ghrah_kernel.client import RemoteError
from ghrah_kernel.mapping import receive_descriptor
from ghrah_kernel.payloads import encode_payload

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="共享映射原型依赖 Linux memfd")
_LEGACY = {"GHRAH_SHARED_MAPPING": "0", "GHRAH_SHARED_MAPPING_LEGACY": "1"}
_CAPACITY = WINDOW_BYTES
_PATH = "/scheme/mapping/demo"


async def mount_mapping(host):
    service = await host.start_service("mapping", "mapping")
    await host.mount(_PATH, service, "mapping")
    return service


async def pending(host, count):
    async with asyncio.timeout(2):
        while (await host.control.stats())["pending_mappings"] != count:
            await asyncio.sleep(0.005)


def maps(pid):
    return Path(f"/proc/{pid}/maps").read_text().count("memfd:ghrah-map")


def descriptors(pid):
    return [fd for fd in Path(f"/proc/{pid}/fd").iterdir() if "memfd:ghrah-map" in _target(fd)]


def _target(fd):
    try:
        return os.readlink(fd)
    except FileNotFoundError:
        return ""


def test_readonly_mapping_survives_revocation_with_only_its_original_bytes():
    async def scenario():
        async with open_service_chain(kernel_env=_LEGACY) as host:
            service = await mount_mapping(host)
            assert len({os.getpid(), host.process.pid, service["pid"]}) == 3
            caller = host.observer
            original = await caller.open_receipt(_PATH)
            handle = original["handle_id"]
            async with caller.map_readonly(handle, "map", {}, capacity=_CAPACITY) as old:
                assert old.data.readonly and old.eof
                assert old.data == b"O" * _CAPACITY
                with pytest.raises(TypeError):
                    old.data[0] = 0
                await pending(host, 0)
                assert maps(os.getpid()) == 1
                assert maps(service["pid"]) == 0
                assert not any(
                    descriptors(pid) for pid in (os.getpid(), host.process.pid, service["pid"])
                )
                await host.control.revoke(
                    {
                        "type": "basis",
                        "scheme_id": original["scheme_id"],
                        "grant_id": "fixture",
                        "revision": 1,
                    }
                )
                with pytest.raises(RemoteError) as denied:
                    async with caller.map_readonly(handle, "map", {}, capacity=8):
                        pytest.fail("旧许可再次交付")
                assert denied.value.code == "REVOKED"
                await caller.close(handle)
                new_handle = await caller.open(_PATH + "/renewed")
                async with caller.map_readonly(new_handle, "map", {}, capacity=_CAPACITY) as new:
                    assert new.data == b"N" * _CAPACITY
                    assert old.data == b"O" * _CAPACITY
                    assert maps(os.getpid()) == 2
                await caller.close(new_handle)
                assert maps(os.getpid()) == 1
            assert maps(os.getpid()) == 0
            await pending(host, 0)
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_revoked_offer_cannot_be_collected_and_drops_kernel_fd():
    async def scenario():
        async with open_service_chain(kernel_env=_LEGACY) as host:
            await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH)
            reply = await caller._request(
                "map",
                handle=handle,
                action="map",
                capacity=_CAPACITY,
                payload=encode_payload({}),
            )
            assert reply.opaque_payload is None
            await pending(host, 1)
            assert len(descriptors(host.process.pid)) == 1
            await caller.revoke({"type": "handle", "handle": handle})
            await pending(host, 0)
            with pytest.raises(RemoteError) as error:
                await receive_descriptor(reply.meta["data_offer"])
            assert error.value.code == "MAPPING_UNAVAILABLE"
            assert not descriptors(host.process.pid)
            await caller.close(handle)
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_host_seals_reject_write_and_duplicate_collection():
    async def scenario():
        async with open_service_chain(kernel_env=_LEGACY) as host:
            await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH)
            reply = await caller._request(
                "map",
                handle=handle,
                action="map",
                capacity=_CAPACITY,
                payload=encode_payload({}),
            )
            offer = reply.meta["data_offer"]
            fd = await receive_descriptor(offer)
            try:
                assert not os.get_inheritable(fd)
                with pytest.raises(OSError) as write_error:
                    os.pwrite(fd, b"X", 0)
                assert write_error.value.errno == errno.EPERM
                with pytest.raises(OSError) as map_error:
                    mmap.mmap(fd, _CAPACITY, access=mmap.ACCESS_WRITE).close()
                assert map_error.value.errno == errno.EPERM
                await pending(host, 0)
                with pytest.raises(RemoteError):
                    await receive_descriptor(offer)
            finally:
                os.close(fd)
        assert not host.final_report["errors"]

    asyncio.run(scenario())


@pytest.mark.parametrize("lost", ["provider", "caller"])
def test_loss_during_publication_reclaims_pending_mapping(lost):
    async def scenario():
        async with open_service_chain(kernel_env=_LEGACY) as host:
            service = await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH)
            probe = await host.peer.open(_PATH)
            obtaining = asyncio.create_task(
                caller._request(
                    "map",
                    handle=handle,
                    action="map",
                    capacity=_CAPACITY,
                    payload=encode_payload({"hold": True}),
                )
            )
            async with asyncio.timeout(1):
                while not await host.peer.call(probe, "probe", {}):
                    await asyncio.sleep(0.005)
            assert maps(service["pid"]) == 1
            if lost == "provider":
                await host.control.kill(service["domain_id"])
                with pytest.raises(RemoteError):
                    await obtaining
            else:
                await caller.aclose()
                with pytest.raises(ConnectionError):
                    await obtaining
                async with asyncio.timeout(2):
                    while await host.peer.call(probe, "probe", {}):
                        await asyncio.sleep(0.005)
                assert maps(service["pid"]) == 0
            await pending(host, 0)
            assert not descriptors(host.process.pid)
        assert not host.final_report["errors"]

    asyncio.run(scenario())


def test_unknown_length_transfer_holds_one_mapping_window_at_a_time():
    async def scenario():
        async with open_service_chain(kernel_env=_LEGACY) as host:
            await mount_mapping(host)
            caller = host.observer
            handle = await caller.open(_PATH + "/stream")
            digest = hashlib.sha256()
            lengths = []
            async with caller.map_windows(handle, "map", {}, capacity=_CAPACITY) as stream:
                async for window in stream:
                    assert maps(os.getpid()) == 1
                    digest.update(window.data)
                    lengths.append(len(window.data))
                    await pending(host, 0)
                    if len(lengths) == 1:
                        assert (await host.peer.stats())["pending_mappings"] == 0
            assert lengths == [_CAPACITY] * 32 + [13]
            expected = hashlib.sha256()
            for index, length in enumerate(lengths):
                expected.update(bytes([index]) * length)
            assert digest.digest() == expected.digest()
            assert maps(os.getpid()) == 0
            async with caller.map_windows(handle, "map", {}, capacity=_CAPACITY) as stream:
                first = await anext(stream)
                assert len(first.data) == _CAPACITY
                await caller.revoke({"type": "handle", "handle": handle})
                with pytest.raises(RemoteError) as error:
                    await anext(stream)
                assert error.value.code == "REVOKED"
            assert maps(os.getpid()) == 0
            await pending(host, 0)
        assert not host.final_report["errors"]

    asyncio.run(scenario())
