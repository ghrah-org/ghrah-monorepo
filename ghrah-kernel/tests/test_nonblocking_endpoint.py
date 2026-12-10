# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import socket
import sys
from multiprocessing.connection import Connection

import pytest

from ghrah_kernel.endpoint import AsyncEndpoint, NonblockingEndpoint
from ghrah_kernel.wire import MAX_MESSAGE_BYTES, MessageConnection, MessageTooLarge

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="验证 Linux Unix 流端点")


@pytest.fixture
async def transport():
    owned, peer = socket.socketpair()
    with owned, peer, Connection(owned.detach()) as connection:
        endpoint = NonblockingEndpoint(MessageConnection(connection))
        peer.setblocking(False)
        try:
            yield endpoint, peer
        finally:
            await endpoint.aclose()


async def test_fragmented_frames_single_receiver_and_eof(transport):
    endpoint, peer = transport
    loop = asyncio.get_running_loop()
    receiving = asyncio.create_task(endpoint.receive())
    await asyncio.sleep(0)
    with pytest.raises(RuntimeError, match="只能有一个接收者"):
        await endpoint.receive()

    for fragment in (b"\x00\x00", b"\x00\x03a", b"bc\x00\x00\x00\x01d"):
        await loop.sock_sendall(peer, fragment)
        await asyncio.sleep(0)
    assert await receiving == b"abc"
    assert await endpoint.receive() == b"d"
    peer.shutdown(socket.SHUT_WR)
    with pytest.raises(EOFError):
        await endpoint.receive()


@pytest.mark.parametrize(
    ("frame", "message"),
    [
        ((0).to_bytes(4), "长度非法"),
        ((MAX_MESSAGE_BYTES + 1).to_bytes(4), "长度非法"),
        (b"\x00\x00", "截断"),
        ((3).to_bytes(4) + b"a", "截断"),
    ],
)
async def test_invalid_or_truncated_frames_fail_without_waiting_for_more(transport, frame, message):
    endpoint, peer = transport
    await asyncio.get_running_loop().sock_sendall(peer, frame)
    peer.shutdown(socket.SHUT_WR)
    with pytest.raises(OSError, match=message):
        await endpoint.receive()


async def test_pending_receive_is_woken_by_idempotent_close(transport):
    endpoint, _ = transport
    receiving = asyncio.create_task(endpoint.receive())
    await asyncio.sleep(0)
    await asyncio.gather(endpoint.aclose(), endpoint.aclose())
    with pytest.raises(EOFError):
        await receiving
    with pytest.raises(ConnectionError):
        await endpoint.receive()


async def test_backpressure_preserves_frames_and_checks_before_each_write(transport):
    endpoint, peer = transport
    endpoint._socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    committed = asyncio.Event()
    allowed = True

    def prepare_first():
        committed.set()
        return b"x" * MAX_MESSAGE_BYTES

    def prepare_waiting():
        return b"available" if allowed else b"withdrawn"

    with pytest.raises(MessageTooLarge):
        await endpoint.send(b"x" * (MAX_MESSAGE_BYTES + 1))
    first = asyncio.create_task(endpoint.send(b"", prepare=prepare_first))
    await asyncio.wait_for(committed.wait(), timeout=2)
    assert not first.done()
    queued = [asyncio.create_task(endpoint.send(b"", prepare=prepare_waiting)) for _ in range(16)]
    await asyncio.sleep(0)
    assert endpoint._send_slots.locked()
    assert not any(task.done() for task in queued)

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    allowed = False
    peer.setblocking(True)
    reader = AsyncEndpoint(MessageConnection(Connection(peer.detach())))
    try:
        async with asyncio.timeout(5):
            assert await reader.receive() == b"x" * MAX_MESSAGE_BYTES
            for _ in queued:
                assert await reader.receive() == b"withdrawn"
            await asyncio.gather(*queued)
        assert not endpoint._send_slots.locked()
    finally:
        await reader.aclose()


async def test_peer_disconnect_wakes_sender_and_releases_queued_writes(transport):
    endpoint, peer = transport
    endpoint._socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    sending = asyncio.create_task(endpoint.send(b"x" * MAX_MESSAGE_BYTES))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not sending.done()
    queued = asyncio.create_task(endpoint.send(b"queued"))
    peer.close()
    for task in (sending, queued):
        with pytest.raises(OSError):
            await task
    assert not endpoint._send_slots.locked()
