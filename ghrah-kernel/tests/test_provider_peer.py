# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立控制容量只用于内核发给服务的取消。"""

import asyncio
import socket
import sys
from multiprocessing import Pipe

import pytest
from test_invocation_delivery import DelayedEndpoint

from ghrah_kernel.endpoint import AsyncEndpoint, NonblockingEndpoint
from ghrah_kernel.kernel.peer import ProviderPeer
from ghrah_kernel.protocol import Envelope
from ghrah_kernel.wire import MessageConnection


async def test_only_internal_cancel_uses_reserved_slot():
    endpoint = DelayedEndpoint()
    async with asyncio.timeout(3), ProviderPeer(endpoint) as peer, asyncio.TaskGroup() as jobs:
        workers = [asyncio.Event() for _ in range(2)]
        live, obsolete = [jobs.create_task(event.wait()) for event in workers]
        for _ in range(16):
            jobs.create_task(peer.exchange({"op": "invoke"}))
        frames = [await endpoint.requests.get() for _ in range(16)]
        queued = jobs.create_task(peer.exchange({"op": "cancel"}))
        jobs.create_task(peer.cancel_invocation("s", "target", live))
        notice = await endpoint.requests.get()
        assert notice.meta == {"op": "cancel", "scheme_id": "s", "invocation_id": "target"}
        assert len(peer._pending) == 17 and not queued.done()
        waiting = jobs.create_task(peer.cancel_invocation("s", "obsolete", obsolete))
        await asyncio.sleep(0)
        assert not waiting.done() and endpoint.requests.empty()
        workers[1].set()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert len(peer._pending) == 17
        for frame in (notice, *frames):
            endpoint.replies.put_nowait(Envelope("response", frame.req_id, {}))
        ordinary = await endpoint.requests.get()
        assert ordinary.meta == {"op": "cancel"}
        endpoint.replies.put_nowait(Envelope("response", ordinary.req_id, {}))
        workers[0].set()
    assert not peer._pending and not peer._cancel_slot.locked()
    assert peer._reader.done()


@pytest.mark.parametrize("reason", ["timeout", "interrupt", "disconnect"])
async def test_cancel_cleanup_and_late_reply(reason):
    endpoint = DelayedEndpoint()
    async with asyncio.timeout(3), ProviderPeer(endpoint) as peer:
        live = asyncio.get_running_loop().create_future()
        active = asyncio.create_task(peer.cancel_invocation("s", "first", live))
        first = await endpoint.requests.get()
        waiting = asyncio.create_task(peer.cancel_invocation("s", "second", live))
        await asyncio.sleep(0)
        assert len(peer._pending) == 1 and endpoint.requests.empty()
        if reason == "disconnect":
            await endpoint.aclose()
            for task in (active, waiting):
                with pytest.raises(ConnectionError):
                    await task
        else:
            if reason == "interrupt":
                active.cancel()
            with pytest.raises(asyncio.CancelledError if reason == "interrupt" else TimeoutError):
                await active
            second = await endpoint.requests.get()
            assert second.req_id != first.req_id and first.req_id not in peer._pending
            endpoint.replies.put_nowait(Envelope("response", first.req_id, {}))
            endpoint.replies.put_nowait(Envelope("response", second.req_id, {}))
            await waiting
        live.set_result(None)
        await peer.cancel_invocation("s", "finished", live)
        assert endpoint.requests.empty()
        assert not peer._pending and not peer._cancel_slot.locked()
    assert peer._reader.done()


async def test_queued_cancel_is_withdrawn_before_commit():
    class Gate(DelayedEndpoint):
        async def send(self, data, *, prepare):
            queued.set()
            await resume.wait()
            await super().send(data, prepare=prepare)

    queued, resume = asyncio.Event(), asyncio.Event()
    endpoint = Gate()
    async with asyncio.timeout(6), ProviderPeer(endpoint) as peer:
        worker = asyncio.get_running_loop().create_future()
        obsolete = asyncio.create_task(peer.cancel_invocation("s", "obsolete", worker))
        await queued.wait()
        worker.set_result(None)
        with pytest.raises(asyncio.CancelledError):
            await obsolete
        live = asyncio.get_running_loop().create_future()
        with pytest.raises(TimeoutError):
            await peer.cancel_invocation("s", "expired", live)
        assert not peer._pending and not peer._cancel_slot.locked()
        assert not peer.stats.active and peer.stats.obsolete == peer.stats.failed == 1
        assert peer.stats.last["status"] == "queue_timeout"
        resume.set()
        fresh = asyncio.create_task(peer.cancel_invocation("s", "fresh", live))
        frame = await endpoint.requests.get()
        assert frame.meta["invocation_id"] == "fresh"
        endpoint.replies.put_nowait(Envelope("response", frame.req_id, {}))
        await fresh
        assert not peer._pending and endpoint.requests.empty()


@pytest.mark.skipif(sys.platform != "linux", reason="Unix 流部分写入")
@pytest.mark.parametrize("factory", [AsyncEndpoint, NonblockingEndpoint])
async def test_abandoned_writer_still_closes_after_partial_frame(factory):
    left, right = Pipe(duplex=True)
    with right, socket.fromfd(left.fileno(), socket.AF_UNIX, socket.SOCK_STREAM) as writer:
        writer.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        endpoint = factory(MessageConnection(left))
        async with asyncio.timeout(4), ProviderPeer(endpoint) as peer:
            submitted = asyncio.Event()
            first = asyncio.create_task(
                peer.exchange(
                    {"op": "invoke"}, b"x" * 59000, prepare=lambda _: submitted.set(), timeout=None
                )
            )
            await submitted.wait()
            assert await asyncio.to_thread(right.poll, 1)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            with pytest.raises(ConnectionError):
                await peer.exchange(
                    {"op": "next"}, timeout=None, prepare=lambda _: pytest.fail("不能续写半帧")
                )
            assert peer.stats.write_timeouts == 1
            assert not peer._pending and not peer._cancel_slot.locked()
            with pytest.raises(OSError, match="end of file"):
                await asyncio.to_thread(right.recv_bytes)
