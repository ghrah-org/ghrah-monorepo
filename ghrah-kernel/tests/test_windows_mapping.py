# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import hashlib
import os
import secrets
import sys
from contextlib import suppress
from pathlib import Path

import pytest
from _mechanism.contracts import BOOTSTRAP, SERVICE_SCHEMES, mechanism_catalog
from _mechanism.mocks.mapping import BULK_SIZE, STREAM_SIZE, WINDOW_BYTES

from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MAX_MESSAGE_BYTES

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="需要原生 Windows Section")
_PATH = "/scheme/mapping/demo"


def test_published_section_survives_and_is_host_readonly():
    from ghrah_kernel import windows_mapping as host

    async def scenario():
        handle = host.allocate(WINDOW_BYTES)
        try:
            with host.MappingView(handle, WINDOW_BYTES, write=True) as staging:
                with memoryview(staging) as old_writer:
                    old_writer[:] = b"O" * WINDOW_BYTES
                    published = await host.freeze(handle, WINDOW_BYTES)
                    try:
                        old_writer[:] = b"N" * WINDOW_BYTES
                        with pytest.raises(OSError):
                            host.MappingView(published, WINDOW_BYTES, write=True)
                        with host.MappingView(published, WINDOW_BYTES, write=False) as snapshot:
                            with memoryview(snapshot) as view:
                                child = view[1:]
                                assert view.readonly
                            with child:
                                with pytest.raises(BufferError):
                                    snapshot.close()
                                assert child == b"O" * (WINDOW_BYTES - 1)
                    finally:
                        host.close_handle(published)
        finally:
            host.close_handle(handle)

    asyncio.run(scenario())


def test_managed_mapping_data_and_reaping(monkeypatch):
    from ghrah_kernel.windows_mapping import Offer
    from ghrah_kernel.windows_pipe import (
        PipeMessages,
        WindowsPipe,
        connect_pipe,
        pipe_address,
        pipe_listener,
    )

    monkeypatch.setenv("GHRAH_WINDOWS_MAPPING", "1")
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join((str(Path(__file__).resolve().parent), os.getenv("PYTHONPATH", ""))),
    )

    async def start(admin, key, kind):
        domain = await admin.spawn(key, kind, spawn_key=key)
        return await admin.register(domain["domain_id"], SERVICE_SCHEMES[kind], "initial")

    async def eventually(admin, **counts):
        async with asyncio.timeout(8):
            while True:
                stats = await admin.stats()
                if all(stats[key] == expected for key, expected in counts.items()):
                    return
                await asyncio.sleep(0.01)

    async def probe(admin, reader, arguments):
        invocation = await admin.invoke(reader, "probe", arguments)
        try:
            async with asyncio.timeout(50):
                while True:
                    try:
                        result = await admin.wait(invocation, timeout_ms=2500)
                    except RemoteError as exc:
                        if exc.code != "WAIT_TIMEOUT":
                            raise
                    else:
                        assert result.error is None, result.error
                        return result.value
        finally:
            await admin.close(invocation)

    async def scenario():
        kernel = Kernel(launch_catalog=mechanism_catalog())
        token = secrets.token_hex(16)
        address = pipe_address()
        with pipe_listener(address) as server, connect_pipe(address) as client:
            server.accept(timeout=1000)
            kernel.attach_caller(
                PipeMessages(server),
                token,
                "bootstrap",
                principal=BOOTSTRAP,
                resolution_scope="mechanism",
                diagnostics=True,
            )
            admin = KernelClient(RpcClient(AsyncEndpoint(PipeMessages(client))))
            try:
                hello = await admin.hello(token, requires_ns_root=False)
                assert "mapping_v2" not in hello
                names = await start(admin, "names", "namespace")
                source = await start(admin, "source", "mapping")
                reader = await start(admin, "reader", "mapping")
                assert len({source["pid"], reader["pid"], os.getpid()}) == 3
                await admin.call(
                    names["scheme_handles"]["ns"],
                    "bind",
                    {"path": _PATH, "target": source["scheme_refs"]["mapping"]},
                )
                reader_handle = reader["scheme_handles"]["mapping"]
                size = 64 * 1024 * 1024
                assert size > MAX_MESSAGE_BYTES
                result = await probe(
                    admin, reader_handle, {"read_mapping": _PATH, "capacity": size}
                )
                assert result == {
                    "pid": reader["pid"],
                    "digest": hashlib.sha256(b"O" * size).hexdigest(),
                }

                expected = hashlib.sha256()
                for pos in range(0, STREAM_SIZE, WINDOW_BYTES):
                    expected.update(
                        bytes([pos // WINDOW_BYTES]) * min(WINDOW_BYTES, STREAM_SIZE - pos)
                    )
                result = await probe(
                    admin, reader_handle, {"read_mapping": _PATH + "/stream", "windows": True}
                )
                assert result == {"pid": reader["pid"], "digest": expected.hexdigest()}
                assert (
                    await probe(admin, reader_handle, {"revoke_mapping": _PATH})
                    == "MAPPING_UNAVAILABLE"
                )
                await eventually(admin, mapping_reserved_bytes=0, pending_mappings=0)

                bulk_window = 4 * 1024 * 1024
                expected = hashlib.sha256()
                for pos in range(0, BULK_SIZE, bulk_window):
                    expected.update(
                        bytes([pos // WINDOW_BYTES % 256]) * min(bulk_window, BULK_SIZE - pos)
                    )
                result = await probe(
                    admin,
                    reader_handle,
                    {
                        "read_mapping": _PATH + "/bulk",
                        "windows": True,
                        "capacity": bulk_window,
                    },
                )
                assert result == {"pid": reader["pid"], "digest": expected.hexdigest()}
                await eventually(admin, mapping_reserved_bytes=0, pending_mappings=0)

                sending = await admin.invoke(
                    reader_handle, "probe", {"hold_mapping": _PATH, "hold_publish": True}
                )
                await eventually(admin, mapping_reserved_bytes=WINDOW_BYTES, pending_mappings=1)
                await admin.cancel(sending)
                await eventually(admin, mapping_reserved_bytes=0, pending_mappings=0)
                with suppress(RemoteError):
                    await admin.close(sending)

                arm, write = Offer.arm, WindowsPipe.write
                failed_pipe = None

                def track_read_offer(offer, *args, **kwargs):
                    nonlocal failed_pipe
                    if not kwargs.get("write"):
                        failed_pipe = offer.pipe
                    return arm(offer, *args, **kwargs)

                def lose_read_receipt(pipe, data, **kwargs):
                    if pipe is failed_pipe:
                        raise BrokenPipeError("已复制读句柄，回执丢失")
                    return write(pipe, data, **kwargs)

                with monkeypatch.context() as fault:
                    fault.setattr(Offer, "arm", track_read_offer)
                    fault.setattr(WindowsPipe, "write", lose_read_receipt)
                    result = await probe(
                        admin, reader_handle, {"read_mapping": _PATH, "capacity": 8}
                    )
                    assert result == {"error": "MAPPING_DELIVERY_UNKNOWN"}
                    await eventually(admin, mapping_reserved_bytes=8, mapping_delivery_unknown=1)

                await admin.invoke(reader_handle, "probe", {"hold_mapping": _PATH})
                await eventually(
                    admin, mapping_reserved_bytes=WINDOW_BYTES + 8, mapping_delivered=2
                )
                await admin.kill(source["domain_id"])
                await eventually(
                    admin, mapping_reserved_bytes=WINDOW_BYTES + 8, mapping_delivered=2
                )
                await admin.kill(reader["domain_id"])
                await eventually(
                    admin, mapping_reserved_bytes=0, pending_mappings=0, mapping_delivered=0
                )
                assert not kernel.errors
            finally:
                try:
                    await admin.shutdown()
                finally:
                    await admin.aclose()
                    await kernel.aclose()

    asyncio.run(scenario())
