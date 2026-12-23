# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""调用被接纳与调用方取得编号之间的资源责任。"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.process_reconciliation import not_created
from ghrah_kernel.protocol import Envelope, ErrorRecord, decode_envelope, encode_envelope
from ghrah_kernel.rpc_requests import submit
from ghrah_kernel.wire import MAX_MESSAGE_BYTES


class DelayedEndpoint:
    """保留已提交帧，测试决定交付成功回执、错误或断连。"""

    max_bytes = MAX_MESSAGE_BYTES

    def __init__(self):
        self.requests = asyncio.Queue()
        self.replies = asyncio.Queue()

    async def send(self, data, *, prepare):
        self.requests.put_nowait(decode_envelope(prepare()))

    async def receive(self):
        reply = await self.replies.get()
        if reply is None:
            raise EOFError
        return encode_envelope(reply)

    async def aclose(self):
        self.replies.put_nowait(None)


@pytest.mark.parametrize("outcome", ["timeout", "reserve", "disconnect", "rejected", "race"])
async def test_only_abandoned_success_closes_observation(outcome):
    endpoint = DelayedEndpoint()
    async with asyncio.timeout(3), RpcClient(endpoint) as rpc:
        if outcome == "timeout":
            with pytest.raises(TimeoutError):
                await rpc.exchange({"op": "invoke"}, timeout=0, creates_invocation=True)
            request = await endpoint.requests.get()
        else:
            operation = (
                submit(rpc, {"admission_generation": "g"}, {}, b"test")
                if outcome == "reserve"
                else KernelClient(rpc).invoke("handle", "run", {})
            )
            task = asyncio.create_task(operation)
            request = await endpoint.requests.get()
            if outcome == "race":
                endpoint.replies.put_nowait(
                    Envelope("response", request.req_id, {"invocation_id": "i"})
                )
                await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        if outcome == "disconnect":
            await endpoint.aclose()
        elif outcome == "rejected":
            endpoint.replies.put_nowait(request.failure("QUOTA_EXCEEDED", "已满"))
        elif outcome != "race":
            endpoint.replies.put_nowait(
                Envelope("response", request.req_id, {"invocation_id": "i"})
            )
        if outcome not in ("disconnect", "rejected"):
            close = await endpoint.requests.get()
            assert close.meta == {"op": "close", "reference": "i"}
            endpoint.replies.put_nowait(Envelope("response", close.req_id, {"closed": True}))
        while rpc._pending or rpc._reclaims:
            await asyncio.sleep(0)
        assert endpoint.requests.empty()


async def test_refusal_requires_invoke_response_not_error_code():
    error = ErrorRecord("QUOTA_EXCEEDED", "已满")
    assert not not_created(RemoteError(error))
    assert not not_created(TimeoutError())
    client = KernelClient(AsyncMock())
    for op, code, rejected in [
        ("invoke", "QUOTA_EXCEEDED", True),
        ("wait", "QUOTA_EXCEEDED", False),
        ("invoke", "INTERNAL_ERROR", False),
        ("invoke", "UNKNOWN", False),
    ]:
        client.rpc.exchange.return_value = Envelope("request", 1).failure(code, "失败")
        with pytest.raises(RemoteError) as failure:
            await client._request(op)
        assert not_created(failure.value) is rejected
