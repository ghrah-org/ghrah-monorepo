# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""使用最终编码长度验证单项和多目标调用等待的边界。"""

from dataclasses import replace

import pytest

from ghrah_kernel.kernel.calls import encode_wait
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.protocol import Envelope, decode_envelope, encode_envelope
from ghrah_kernel.wire import MAX_MESSAGE_BYTES, MessageTooLarge


def receipt(multi=False):
    meta = {
        "invocation_id": "invocation:1234",
        "settlement_state": "TIMED_OUT",
        "dispatch_fact": "DISPATCHED",
        "effect_evidence": "UNKNOWN",
        "policy_action_required": True,
        "call_error": {"code": "TIMED_OUT", "message": "超时，效果未知"},
        "delivery_status": "DELIVERED",
    }
    if multi:
        meta["target"] = {"kind": "invocation", "reference": meta["invocation_id"]}
    return Envelope("response", 65536, meta)


@pytest.mark.parametrize("multi", [False, True])
def test_encoded_limit_is_inclusive_and_preserves_the_original_error(multi):
    reply = receipt(multi)
    body = b"x" * MAX_MESSAGE_BYTES
    overhead = len(encode_envelope(replace(reply, opaque_payload=body[:-1]))) - len(body[:-1])
    for delta in (-1, 0, 1):
        candidate = replace(reply, opaque_payload=body[: MAX_MESSAGE_BYTES - overhead + delta])
        raw = encode_envelope(candidate)
        assert len(raw) == MAX_MESSAGE_BYTES + delta
        actual = encode_wait(candidate, MAX_MESSAGE_BYTES)
        if delta <= 0:
            assert actual == raw
        else:
            assert len(actual) <= MAX_MESSAGE_BYTES
            assert decode_envelope(actual) == replace(
                reply, meta={**reply.meta, "delivery_status": "MESSAGE_TOO_LARGE"}
            )
            assert encode_envelope(candidate) == raw


@pytest.mark.parametrize("status", ["DELIVERED", "REVOKED", "STALE_REFERENCE"])
@pytest.mark.parametrize("field", ["message", "code"])
def test_oversize_provider_error_is_bounded_without_masking_revocation(status, field):
    reply = receipt(multi=True)
    reply.meta["delivery_status"] = status
    reply.meta["call_error"][field] = "长" * 22000
    result = decode_envelope(encode_wait(reply, 512))
    expected = "MESSAGE_TOO_LARGE" if status == "DELIVERED" else status
    assert result.meta["delivery_status"] == expected
    assert result.meta["target"] == reply.meta["target"]
    assert result.meta["call_error"]["code"] == (
        "TIMED_OUT" if field == "message" else "MESSAGE_TOO_LARGE"
    )
    assert result.meta["policy_action_required"] is True
    assert result.opaque_payload is None


def test_endpoint_too_small_for_settlement_never_receives_an_oversize_frame():
    reply = receipt()
    error = decode_envelope(encode_wait(reply, 160))
    assert error.req_id == reply.req_id
    assert error.error.code == "MESSAGE_TOO_LARGE"
    with pytest.raises(MessageTooLarge):
        encode_wait(reply, 1)


async def test_only_multi_target_exceeds_limit_then_revoke_at_final_send():
    kernel = Kernel()
    session = kernel._new_session("observer", None, "observer", False)
    handle = session.hello["sys_handle"]
    invoke = Envelope("request", 1, {"handle": handle, "action": "info"}, b"{}")
    reference = kernel.calls.invoke(session, invoke)["invocation_id"]
    record = kernel.invocations[reference]
    await record.task
    single = Envelope("request", 2, {"op": "wait", "invocation": reference})
    target = {"kind": "invocation", "reference": reference}
    multi = Envelope("request", 3, {"op": "wait", "targets": [target]})

    class Endpoint:
        max_bytes = MAX_MESSAGE_BYTES
        revoke = False

        async def send(self, data, *, prepare):
            if self.revoke:
                await kernel.references.revoke(session, {"type": "handle", "handle": handle})
            self.data = prepare()
            assert len(self.data) <= self.max_bytes
            self.reply = decode_envelope(self.data)

    endpoint = Endpoint()
    try:
        await kernel._answer(endpoint, session, single)
        endpoint.max_bytes = len(endpoint.data)
        await kernel._answer(endpoint, session, multi)
        assert endpoint.reply.meta["delivery_status"] == "MESSAGE_TOO_LARGE"
        assert endpoint.reply.meta["target"] == target
        assert endpoint.reply.opaque_payload is None
        await kernel._answer(endpoint, session, single)
        assert endpoint.reply.opaque_payload == record.result is not None
        endpoint.revoke = True
        await kernel._answer(endpoint, session, multi)
        assert endpoint.reply.meta["delivery_status"] == "REVOKED"
        assert endpoint.reply.opaque_payload is None
    finally:
        await kernel._close(session, reference)
        await kernel.aclose()
