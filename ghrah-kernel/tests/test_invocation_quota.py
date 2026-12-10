# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import secrets
from multiprocessing import Pipe

import pytest

from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection


@pytest.fixture
async def kernel():
    runtime = Kernel()
    try:
        yield runtime
    finally:
        await runtime.aclose()


async def connect(kernel, role="observer"):
    own, peer = Pipe(duplex=True)
    token = secrets.token_hex(16)
    kernel.attach_caller(peer, token, role, principal="quota-test")
    client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own))))
    await client.hello(token, requires_ns_root=False)
    return client, kernel.sessions[client.session["session_id"]], kernel._connections[-1][1]


async def invoke_now(client):
    return await client.invoke(client.session["time_handle"], "now", {})


async def completed_call(kernel, client):
    reference = await invoke_now(client)
    assert (await client.wait(reference)).settlement_state == "COMPLETED"
    await kernel.invocations[reference].task
    return reference


async def test_retained_calls_fill_only_the_owning_session_and_close_reuses_one_slot(kernel):
    client, session, _ = await connect(kernel)
    peer, peer_session, _ = await connect(kernel)
    try:
        references = [await completed_call(kernel, client) for _ in range(64)]
        assert session.invocation_records == 64
        with pytest.raises(RemoteError) as failure:
            await invoke_now(client)
        assert failure.value.code == "QUOTA_EXCEEDED"
        assert (await client.wait(references[-1])).settlement_state == "COMPLETED"

        await completed_call(kernel, peer)
        assert peer_session.invocation_records == 1
        assert await client.close(references[0]) == {"closed": True}
        with pytest.raises(RemoteError) as failure:
            await client.close(references[0])
        assert failure.value.code == "INVALID_HANDLE"

        await completed_call(kernel, client)
        assert session.invocation_records == 64
        with pytest.raises(RemoteError) as failure:
            await invoke_now(client)
        assert failure.value.code == "QUOTA_EXCEEDED"
    finally:
        await client.aclose()
        await peer.aclose()


async def test_inflight_close_disconnect_and_shutdown_release_each_record_once(kernel, monkeypatch):
    admin, admin_session, _ = await connect(kernel, "bootstrap")
    client, session, serve = await connect(kernel)
    gate = asyncio.Event()
    execute = kernel.calls.execute

    async def gated_execute(invocation, obj, scheme):
        if invocation.owner is session:
            await gate.wait()
        return await execute(invocation, obj, scheme)

    try:
        retained = await completed_call(kernel, client)
        await completed_call(kernel, admin)
        monkeypatch.setattr(kernel.calls, "execute", gated_execute)
        closing = await invoke_now(client)
        closing_task = kernel.invocations[closing].task
        assert await client.close(closing) == {"closed": True}
        assert session.invocation_records == 2
        with pytest.raises(RemoteError) as failure:
            await client.close(closing)
        assert failure.value.code == "INVALID_HANDLE"
        assert session.invocation_records == 2

        disconnecting = await invoke_now(client)
        disconnecting_task = kernel.invocations[disconnecting].task
        await client.aclose()
        async with asyncio.timeout(2):
            await serve
            assert retained not in kernel.invocations
            assert session.invocation_records == 2
            gate.set()
            await asyncio.gather(closing_task, disconnecting_task)
        assert session.invocation_records == 0
        assert admin_session.invocation_records == 1

        report = await admin.shutdown()
        assert report["clean"] and report["stats"]["invocations"] == 0
        assert admin_session.invocation_records == session.invocation_records == 0
    finally:
        gate.set()
        await client.aclose()
        await admin.aclose()
