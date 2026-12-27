# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立控制容量只用于内核发给服务的取消。"""

import asyncio

import pytest
from test_invocation_delivery import DelayedEndpoint

from ghrah_kernel.kernel.peer import ProviderPeer
from ghrah_kernel.protocol import Envelope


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
