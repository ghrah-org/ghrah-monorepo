# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""请求方向的线格式、确认遗失和拒绝路径。"""

import json
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_rpc_payload_contract import ASSETS

from ghrah_kernel import rpc_requests
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import Envelope
from ghrah_kernel.rpc_payload import REQUESTS
from ghrah_kernel.rpc_requests import RequestError, receive_request, submit

SAMPLE = json.loads((ASSETS / "requests.json").read_text())


@pytest.mark.parametrize("confirmed", [True, False, None])
async def test_uncertain_commit_queries_same_invocation_once(monkeypatch, confirmed):
    ref = SAMPLE["dispatch"]["rpc_payload_ref"]
    key = SAMPLE["commit"]["invocation"]
    meta = dict(invocation_id=key, reference=ref["reference"], window_bytes=2, data_offer={})
    response = (
        Envelope("response", 3, dict(invocation_id=key, committed=confirmed))
        if confirmed is not None
        else ConnectionError()
    )
    rpc = SimpleNamespace(
        exchange=AsyncMock(side_effect=[Envelope("response", 1, meta), TimeoutError(), response])
    )
    monkeypatch.setattr(rpc_requests, "receive_descriptor", AsyncMock(return_value=7))
    write = Mock()
    monkeypatch.setattr(rpc_requests, "_write", write)
    task = submit(
        rpc,
        ref,
        dict(handle="handle:7", action="context", deadline=None),
        SAMPLE["body_utf8"].encode(),
    )
    if confirmed:
        assert (await task).meta["invocation_id"] == key
    else:
        with pytest.raises(RequestError) as caught:
            await task
        assert caught.value.invocation_id == key and caught.value.code == "MAPPING_DELIVERY_UNKNOWN"
    write.assert_called_once_with(7, b"123", 2, None)
    assert [call.args[0] for call in rpc.exchange.await_args_list] == [
        SAMPLE[x] for x in ("reserve", "commit", "query")
    ]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("old", "NOT_SUPPORTED"),
        ("result", "INVALID_ARGUMENT"),
        ("generation", "STALE_REFERENCE"),
        ("window", "PROTOCOL_ERROR"),
        ("quota", "MAPPING_QUOTA_EXCEEDED"),
        ("inline", "INVALID_ARGUMENT"),
    ],
)
async def test_reject_before_receiving_descriptor(monkeypatch, change, code):
    receive = AsyncMock()
    monkeypatch.setattr(rpc_requests, "receive_descriptor", receive)
    meta = json.loads(json.dumps(SAMPLE["dispatch"]))
    if change == "generation":
        meta[REQUESTS]["admission_generation"] = "g2"
    if change == "window":
        meta[REQUESTS]["window_bytes"] = 0
    if change == "result":
        meta["rpc_payload_ref"]["direction"] = "result"
    request = Envelope("request", 1, meta, b"123" if change == "inline" else None)
    with pytest.raises(RemoteError) as caught:
        await receive_request(request, None, change != "old", 2 if change == "quota" else 3)
    assert caught.value.code == code
    receive.assert_not_awaited()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
def test_unaligned_request_windows_release_each_view_and_reject_truncation():
    body = ("字" * 8001 + "  ").encode()
    with tempfile.TemporaryFile() as stream:
        stream.truncate(len(body))
        fd = stream.fileno()
        rpc_requests._write(os.dup(fd), body, 4097, None)
        parts = []
        previous = None
        for offset, part in rpc_requests._windows(os.dup(fd), len(body), 4097, None, write=False):
            if previous is not None:
                with pytest.raises(ValueError):
                    previous.tobytes()
            assert part.readonly and offset == len(parts) * 4097 and len(part) <= 4097
            parts.append(bytes(part))
            previous = part
        assert b"".join(parts) == body
        for size, deadline, code in [
            (len(body) + 1, None, "PROTOCOL_ERROR"),
            (len(body), 0, "TIMED_OUT"),
        ]:
            copy = os.dup(fd)
            with pytest.raises(RequestError) as err:
                list(rpc_requests._windows(copy, size, 4097, deadline, write=False))
            assert err.value.code == code
            with pytest.raises(OSError):
                os.fstat(copy)
