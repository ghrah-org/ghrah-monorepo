# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""普通调用的版本协商、真实 E1 尺寸与旧端互通。"""

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_provider import SCHEMES, Endpoint, bind, invocation, request

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel.calls import Calls
from ghrah_kernel.kernel.rpc_payload import (
    STOP_MESSAGE,
    dispatch_meta,
    handle_receipt,
    negotiate,
    provider_meta,
    result_budget,
)
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel.tables import KernelFault, ObjectRecord, Scheme
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.protocol import Envelope, ErrorRecord, decode_envelope, encode_envelope
from ghrah_kernel.provider import Provider, ProviderResult
from ghrah_kernel.rpc_payload import (
    MAX_SEQUENCE,
    RPC_PAYLOAD,
    VERSION,
    accepted_selection,
    encode_inline,
    inline_budget,
    provider_actions,
    reference_error,
    representation,
    request_limits,
)
from ghrah_kernel.wire import MAX_MESSAGE_BYTES, MessageTooLarge

ASSETS = Path(__file__).resolve().parents[2] / "contracts/kernel/rpc-payload/v1"
SPEC = json.loads((ASSETS / "contract.json").read_text())
VECTORS = json.loads((ASSETS / "e1-vectors.json").read_text())
CASES = json.loads((ASSETS / "cases.json").read_text())


def vector(name):
    frame = bytes.fromhex(VECTORS[name]["frame"])
    assert len(frame) - 4 == int.from_bytes(frame[:4], "big")
    return decode_envelope(frame[4:])


def test_common_contract_and_reference_vectors():
    assert SPEC["version"] == VERSION and SPEC["extension"] == RPC_PAYLOAD
    assert SPEC["frame_bytes"] == MAX_MESSAGE_BYTES and SPEC["mapped_directions"] == []
    assert int(SPEC["max_sequence"]) == MAX_SEQUENCE
    for key, case in VECTORS.items():
        message = vector(key)
        assert encode_envelope(message) == bytes.fromhex(case["frame"])[4:]
        assert message.meta == case["envelope"]["meta"]
    for key, options in CASES["references"].items():
        body = vector(key)
        assert (
            reference_error(
                body,
                options["direction"],
                allowed=options["allowed"],
                generation=SPEC["selection"]["admission_generation"],
            )
            == options["error"]
        )
        if "rpc_payload_ref" in body.meta:
            assert reference_error(body, options["direction"]) is not None
    for case in CASES["choices"]:
        assert (
            representation(case["size"], case["first"], case["second"], mapped=case["mapped"])
            == case["expected"]
        )


@pytest.mark.parametrize("case", CASES["negotiation"])
def test_common_negotiation_cases(case, monkeypatch):
    monkeypatch.setattr("ghrah_kernel.rpc_payload.local_backend", lambda: SPEC["backend"])
    monkeypatch.setattr("ghrah_kernel.kernel.rpc_payload.local_backend", lambda: SPEC["backend"])
    mappings = SimpleNamespace(
        shared_enabled=True,
        policy=SimpleNamespace(state="enabled", start=lambda: SimpleNamespace(identifier="g1")),
    )
    session = SimpleNamespace(domain_id="d1")
    caller = vector(case["caller"]).meta
    hello = negotiate(mappings, session, caller.get(RPC_PAYLOAD, ...))
    if hello:
        assert hello[RPC_PAYLOAD] == SPEC["selection"]
    actions = {}
    if case["provider"]:
        provider = vector(case["provider"]).meta
        actions = provider_actions(provider[RPC_PAYLOAD], provider["schemes"])
    enabled = hello.get(RPC_PAYLOAD, {}).get("directions", [])
    assert [d for d in enabled if d in actions.get("probe", {}).get(case["action"], [])] == case[
        "directions"
    ]


def test_invalid_offers_and_disabled_host(monkeypatch):
    monkeypatch.setattr("ghrah_kernel.rpc_payload.local_backend", lambda: SPEC["backend"])
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "0")
    kernel = Kernel()
    service = SimpleNamespace(domain_id="managed")
    assert not negotiate(kernel.mappings, service, SPEC["caller"])
    for bad in ({"versions": [True]}, {"directions": ["request", "request"]}, {"role": "reader"}):
        with pytest.raises(KernelFault) as denied:
            negotiate(kernel.mappings, service, {**SPEC["caller"], **bad})
        assert denied.value.code == "INVALID_ARGUMENT"
    for actions in (
        {"unknown": {}},
        {"probe": {"other": ["result"]}},
        {"probe": {"effect": ["read"]}},
    ):
        with pytest.raises(ValueError):
            provider_actions(
                {**SPEC["provider"], "actions": actions}, vector("provider actions").meta["schemes"]
            )


@pytest.mark.parametrize("case", CASES["sizes"])
def test_cbor_headers_are_not_subtracted_as_a_constant(case):
    envelope = Envelope("request", 24, {"action": "中文"})
    length = case["length"]
    size = len(encode_envelope(envelope)) - 1 + case["bytes"]
    assert inline_budget(envelope, size) == length
    assert inline_budget(envelope, size - 1) < length
    assert len(encode_inline(replace(envelope, opaque_payload=b"x" * length), size, length)) == size


@pytest.mark.parametrize("req_id", [23, 24, 255, 256, 65535, 65536, MAX_SEQUENCE])
def test_four_hops_use_actual_size_and_recheck_when_conservative(req_id):
    session = SimpleNamespace(
        session_id="session:1", principal="测试用户", domain_id="domain:2", resolution_scope="域"
    )
    obj = ObjectRecord("o", "scheme:3", "provider:4")
    invocation_id = f"invocation:{req_id}"
    meta = provider_meta(session, obj, "查询", invocation_id, 4.25, 65001)
    for envelope in (
        Envelope(
            "request", req_id, {"op": "invoke", "handle": "h", "action": "查询", "deadline": 4.25}
        ),
        Envelope("request", req_id, meta),
        Envelope("response", req_id, {"reported_effect": "EFFECT_OCCURRED"}),
        Envelope(
            "response",
            req_id,
            {
                "invocation_id": invocation_id,
                "target": {"kind": "invocation", "reference": invocation_id},
                "settlement_state": "CANCELLED",
                "dispatch_fact": "DISPATCHED",
                "call_error": {"code": "CANCELLED", "message": STOP_MESSAGE},
                "effect_evidence": "PROVIDER_REPORTED_NO_EFFECT",
                "policy_action_required": False,
                "delivery_status": "DELIVERED",
            },
        ),
    ):
        limit = inline_budget(envelope, MAX_MESSAGE_BYTES)
        for delta in (-1, 0, 1):
            message = replace(envelope, opaque_payload=b"x" * (limit + delta))
            assert len(encode_envelope(message)) == MAX_MESSAGE_BYTES + delta
            if delta <= 0:
                assert encode_inline(message, MAX_MESSAGE_BYTES, limit - 2) == encode_envelope(
                    message
                )
            else:
                with pytest.raises(MessageTooLarge):
                    encode_inline(message, MAX_MESSAGE_BYTES, limit)
    assert result_budget(invocation_id, MAX_MESSAGE_BYTES) <= limit


async def test_impersonated_reference_never_dispatches_to_handler():
    calls = []

    provider = Provider(
        Endpoint(),
        "secret",
        SCHEMES,
        open_handler=lambda *_: {},
        invoke_handler=lambda *args: calls.append(args) or ProviderResult({}, "NO_EFFECT"),
        rpc_payload_actions={"test": {"run": ["result"]}},
    )
    await bind(provider)
    described = await request(provider, op="describe", enrollment="secret")
    assert described.meta[RPC_PAYLOAD]["actions"] == {"test": {"run": ["result"]}}
    original = invocation()
    for field, value, expected in (
        ("rpc_payload_ref", vector("reference").meta["rpc_payload_ref"], "INVALID_ARGUMENT"),
        ("rpc_payload", {"version": 1, "result": True}, "INVALID_ARGUMENT"),
    ):
        await provider._answer(replace(original, meta={**original.meta, field: value}))
        assert (await provider.endpoint.outgoing.get()).error.code == expected
    assert not calls


@pytest.mark.skipif(sys.platform != "linux", reason="受管普通调用的首个预算后端为 Linux")
async def test_narrowed_handle_and_tight_second_hop_preserve_old_inline_calls(monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    kernel = Kernel()
    session = kernel._new_session("service", "d1", "caller", False, payload_offer=SPEC["caller"])
    obj = ObjectRecord("o", "s", "p")
    scheme = Scheme(
        "s",
        "d2",
        "probe",
        "probe/v1",
        frozenset(("context", "effect")),
        payload_actions=SPEC["provider"]["actions"]["probe"],
    )
    kernel.schemes["s"] = scheme
    endpoint = SimpleNamespace(max_bytes=MAX_MESSAGE_BYTES)
    peer = SimpleNamespace(
        endpoint=endpoint, exchange=AsyncMock(return_value=Envelope("response", 1))
    )
    domain = SimpleNamespace(peer=peer, state="ready", reaped=False)
    monkeypatch.setattr(kernel.processes, "get", lambda _: domain)
    handle = kernel.references.install(session, obj, {"context"})
    kernel.objects[obj.object_id] = obj
    try:
        receipt = handle_receipt(kernel, session, handle, obj, {"handle_id": handle.handle_id})
        assert set(receipt[RPC_PAYLOAD]["actions"]) == {"context"}
        smaller = kernel.references.dup(session, {"handle": handle.handle_id, "actions": []})
        assert RPC_PAYLOAD not in smaller
        for name, code in (
            ("reference", "NOT_SUPPORTED"),
            ("dual", "INVALID_ARGUMENT"),
            ("missing permission", "ACCESS_DENIED"),
        ):
            incoming = vector(name)
            incoming.meta["handle"] = handle.handle_id
            with pytest.raises(KernelFault) as denied:
                kernel.calls.invoke(session, incoming)
            assert denied.value.code == code and not kernel.invocations
        item = SimpleNamespace(
            owner=session,
            invocation_id="invocation:66",
            deadline=None,
            action="context",
            payload=b"{}",
        )
        hint = dispatch_meta(kernel, item, obj, scheme, domain)
        assert hint[RPC_PAYLOAD]["result"] == result_budget(item.invocation_id, session.frame_limit)
        bare = {k: v for k, v in hint.items() if k != RPC_PAYLOAD}
        item.payload = b"x" * inline_budget(
            Envelope("request", MAX_SEQUENCE, bare), endpoint.max_bytes
        )
        assert dispatch_meta(kernel, item, obj, scheme, domain) == bare
        await kernel.references.revoke(session, {"type": "handle", "handle": handle.handle_id})
        with pytest.raises(KernelFault) as denied:
            kernel.calls.invoke(
                session,
                Envelope("request", 1, {"handle": handle.handle_id, "action": "context"}, b"{}"),
            )
        assert denied.value.code == "REVOKED"
        assert not kernel.invocations
    finally:
        await kernel.aclose()


def test_invalid_selections_cannot_enable_a_new_direction_or_generation(monkeypatch):
    monkeypatch.setattr("ghrah_kernel.rpc_payload.local_backend", lambda: SPEC["backend"])
    selected = SPEC["selection"]
    assert accepted_selection(selected, ("request", "result"))
    assert not accepted_selection(selected, ("request",))
    for invalid in (
        {"version": True},
        {"version": 2},
        {"backend": "unknown"},
        {"mapped_directions": ["request"]},
    ):
        assert not accepted_selection({**selected, **invalid}, ("request", "result"))
    assert request_limits(selected, vector("handle budgets").meta) == {"context": 65000}
    for invalid in (
        {"version": 2},
        {"admission_generation": "old"},
        {"actions": {"context": {"request": True}}},
    ):
        assert request_limits(selected, {RPC_PAYLOAD: {**SPEC["handle"], **invalid}}) == {}


async def test_caller_uses_only_negotiated_handle_budget_and_encodes_once(monkeypatch):
    encoder = Mock(wraps=encode_payload)
    monkeypatch.setattr("ghrah_kernel.kernel_client.encode_payload", encoder)
    monkeypatch.setattr("ghrah_kernel.rpc_payload.local_backend", lambda: SPEC["backend"])
    rpc = SimpleNamespace(
        exchange=AsyncMock(
            side_effect=[
                vector("hello selection"),
                vector("handle budgets"),
                Envelope("response", 3, {"invocation_id": "i"}),
                vector("result reference"),
                Envelope("response", 5, {"closed": True}),
                Envelope("response", 6, {"invocation_id": "j"}),
            ]
        )
    )
    caller = KernelClient(rpc)
    await caller.hello("x", rpc_payload_directions=("request", "result"))
    handle = await caller.open("/probe")
    assert await caller.invoke(handle, "context", {"n": 1}) == "i"
    assert rpc.exchange.call_count == 3
    encoder.assert_called_once_with({"n": 1})
    assert rpc.exchange.call_args.kwargs["downstream"] == 65000
    assert rpc.exchange.call_args.args[1] == b'{"n": 1}'
    with pytest.raises(RemoteError) as caught:
        await caller.wait("i")
    assert caught.value.code == "NOT_SUPPORTED"
    await caller.close(handle)
    await caller.invoke(handle, "context", {})
    assert "downstream" not in rpc.exchange.call_args.kwargs


def test_budget_does_not_override_first_hop_or_materialize_impossible_body(monkeypatch):
    message = Envelope("request", 2, {"op": "invoke"}, b"x" * 1025)

    def fail(_):
        pytest.fail("正文单独超限，不应拼接信封")

    monkeypatch.setattr("ghrah_kernel.rpc_payload.encode_envelope", fail)
    with pytest.raises(MessageTooLarge):
        encode_inline(message, 1024, 2048)


@pytest.mark.parametrize("state", ["COMPLETED", "TIMED_OUT", "CANCELLED", "SHUTDOWN", "REVOKED"])
def test_result_limit_covers_live_settlement_fields_and_both_wait_forms(state):
    reference = f"invocation:{MAX_SEQUENCE}"
    budget = result_budget(reference, MAX_MESSAGE_BYTES)
    for effect in ("UNKNOWN", "PROVIDER_REPORTED_NO_EFFECT", "PROVIDER_REPORTED_EFFECT"):
        invocation = SimpleNamespace(
            invocation_id=reference,
            state=state,
            dispatched=True,
            effect=effect,
            error=None if state == "COMPLETED" else ErrorRecord(state, STOP_MESSAGE),
            policy_action_required=state == "TIMED_OUT",
            result=b"x" * budget,
        )
        facts, body = Calls.facts(invocation)
        facts["delivery_status"] = "DELIVERED"
        for multi in (False, True):
            if multi:
                facts["target"] = {"kind": "invocation", "reference": reference}
            frame = encode_envelope(Envelope("response", MAX_SEQUENCE, facts, body))
            assert len(frame) <= MAX_MESSAGE_BYTES
            if multi and state == "TIMED_OUT" and effect == "PROVIDER_REPORTED_NO_EFFECT":
                assert len(frame) == MAX_MESSAGE_BYTES


async def test_provider_uses_hint_once_and_preserves_inline_if_only_conservative_limit_exceeded(
    monkeypatch,
):
    encoder = Mock(wraps=encode_payload)
    monkeypatch.setattr("ghrah_kernel.provider.encode_payload", encoder)
    select = Mock(wraps=representation)
    monkeypatch.setattr("ghrah_kernel.rpc_payload.representation", select)
    handler = Mock(return_value=ProviderResult("完整值", "EFFECT_OCCURRED"))
    provider = Provider(
        Endpoint(),
        "secret",
        SCHEMES,
        open_handler=lambda *_: {},
        invoke_handler=handler,
        rpc_payload_actions={"test": {"run": ["result"]}},
    )
    await bind(provider)
    original = invocation()
    await provider._answer(
        replace(original, meta={**original.meta, RPC_PAYLOAD: {"version": 1, "result": 1}})
    )
    reply = await provider.endpoint.outgoing.get()
    assert reply.opaque_payload == encode_payload("完整值")
    assert reply.meta["reported_effect"] == "EFFECT_OCCURRED"
    assert handler.call_count == select.call_count == 1
    encoder.assert_called_once_with("完整值")
    assert select.call_args.args[2] == 1
