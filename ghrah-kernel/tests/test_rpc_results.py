# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""普通调用的结果版本、窗口故障与领取资格。"""

import asyncio
import hashlib
import json
import mmap
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from _kernel_vectors import load
from test_provider import SCHEMES, Endpoint, bind, invocation

from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel.tables import Invocation, KernelFault, ObjectRecord, Scheme
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.mapping_contract import offer
from ghrah_kernel.protocol import Envelope
from ghrah_kernel.provider import Provider, ProviderResult, check_write_result
from ghrah_kernel.rpc_payload import REFERENCE, RESULTS, RPC_PAYLOAD, inline_budget

SAMPLES = load()
SPEC = SAMPLES["rpc/contract"]
SAMPLE = SAMPLES["rpc/results"]


async def test_write_result_budget_is_per_invocation_and_preserves_late_effects() -> None:
    """同一 Provider 按单次协商预检。提交后临时额度耗尽仍须报告已生效。"""
    writes = []
    value = "字" * 2000

    async def write(context, action, arguments):
        await asyncio.sleep(0)
        check_write_result(value)
        writes.append(context.invocation_id)
        return ProviderResult(value, "EFFECT_OCCURRED")

    provider = Provider(
        Endpoint(),
        "secret",
        SCHEMES,
        open_handler=lambda *_: {},
        invoke_handler=write,
        rpc_payload_actions={"test": {"run": ["result"]}},
    )
    await bind(provider)
    mapped = invocation(2)
    mapped.meta[RPC_PAYLOAD] = SAMPLE["provider_hint"]
    await asyncio.gather(provider._answer(invocation(1)), provider._answer(mapped))
    replies = {}
    for _ in range(2):
        reply = await provider.endpoint.outgoing.get()
        replies[reply.req_id] = reply
    assert replies[1].error.code == "MESSAGE_TOO_LARGE"
    assert replies[1].meta["reported_effect"] == "NO_EFFECT"
    assert REFERENCE in replies[2].meta and writes == ["i2"]
    provider.results.limits = replace(provider.results.limits, size=1000)
    over = invocation(3)
    over.meta[RPC_PAYLOAD] = SAMPLE["provider_hint"]
    await provider._answer(over)
    rejected = await provider.endpoint.outgoing.get()
    assert rejected.error.code == "MAPPING_QUOTA_EXCEEDED"
    assert rejected.meta["reported_effect"] == "NO_EFFECT" and writes == ["i2"]
    provider.results.limits = replace(provider.results.limits, size=9000)
    late = invocation(4)
    late.meta[RPC_PAYLOAD] = SAMPLE["provider_hint"]
    await provider._answer(late)
    failed = await provider.endpoint.outgoing.get()
    assert failed.meta["rpc_result_error"] == "MAPPING_QUOTA_EXCEEDED"
    assert failed.meta["reported_effect"] == "EFFECT_OCCURRED" and writes == ["i2", "i4"]
    provider.results.clear()


async def test_provider_freezes_only_outside_both_hop_budgets():
    values = []
    provider = Provider(
        Endpoint(),
        "secret",
        SCHEMES,
        open_handler=lambda *_: {},
        invoke_handler=lambda *_: ProviderResult(values[-1], "EFFECT_OCCURRED"),
        rpc_payload_actions={"test": {"run": ["result"]}},
    )
    await bind(provider)
    for index in range(1, 7):
        reply = Envelope("response", index, {"reported_effect": "EFFECT_OCCURRED"})
        first = inline_budget(reply, provider.endpoint.max_bytes)
        downstream = first - 100 if index <= 3 else first + 100
        n = min(first, downstream) + (index - 1) % 3 - 1
        values.append("x" * (n - 2))
        req = invocation(index)
        req.meta[RPC_PAYLOAD] = {**SAMPLE["provider_hint"], "result": downstream}
        await provider._answer(req)
        result = await provider.endpoint.outgoing.get()
        assert result.error is None
        if index % 3:
            assert len(result.opaque_payload) == n and REFERENCE not in result.meta
            assert not provider.results.items
        else:
            assert result.opaque_payload is None
            ref = result.meta[REFERENCE]
            assert ref["length"] == provider.results.used == n
            data = bytearray(n)
            read = {
                **req.meta,
                "offset": 0,
                "result_invocation": req.meta["invocation_id"],
                "result_reference": ref["reference"],
            }
            assert provider.results.read(read, memoryview(data)).eof
            assert json.loads(data) == values[-1]
            provider.results.clear()
            assert provider.results.used == 0


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("none", "DELIVERED"),
        ("offset", "PROTOCOL_ERROR"),
        ("version", "PROTOCOL_ERROR"),
        ("eof", "PROTOCOL_ERROR"),
        ("digest", "PROTOCOL_ERROR"),
        ("decode", "PROTOCOL_ERROR"),
        ("return", "MAPPING_DELIVERY_UNKNOWN"),
        ("empty", "PROTOCOL_ERROR"),
        ("quota", "MAPPING_QUOTA_EXCEEDED"),
        ("timeout", "TIMED_OUT"),
    ],
)
async def test_result_reader_validates_and_returns_every_view(monkeypatch, fault, expected):
    sample = SAMPLE["wait"]
    ref = sample[REFERENCE].copy()
    body = SAMPLE["body_utf8"].encode()
    assert hashlib.sha256(body).hexdigest() == ref["reference"].split(":")[1]
    if fault == "decode":
        body = b"bad"
        ref["reference"] = ref["reference"][:33] + hashlib.sha256(body).hexdigest()
    if fault == "digest":
        body = b"999"
    actions = []
    regions = []

    async def exchange(meta, *args, **kwargs):
        op = meta.get("operation", meta["op"])
        actions.append(op)
        if op == "wait":
            return Envelope("response", 1, {**sample, REFERENCE: ref})
        if op == "rpc_result":
            kwargs["prepare"](Envelope("request", 2, meta))
            if fault == "timeout":
                raise TimeoutError
            assert {**meta, "deadline": 600, "reference": SAMPLE["claim"]["reference"]} == SAMPLE[
                "claim"
            ]
            assert meta["reference"] == ref["reference"]
            return Envelope(
                "response",
                2,
                {
                    "offset": int(fault == "offset"),
                    "eof": fault != "eof",
                    "length": 0 if fault == "empty" else len(body),
                    "transfer": "t",
                    "reference": "r",
                    "data_offer": {},
                    "version": "wrong" if fault == "version" else ref["reference"],
                },
            )
        if op == "release" and fault == "return":
            raise TimeoutError
        return Envelope("response", 3)

    def region(*args, **kwargs):
        view = mmap.mmap(-1, len(body))
        view[:] = body
        regions.append(view)
        return view

    monkeypatch.setattr("ghrah_kernel.mapping.receive_descriptor", AsyncMock(return_value=42))
    monkeypatch.setattr("ghrah_kernel.mapping.map_descriptor", region)
    client = KernelClient(SimpleNamespace(exchange=exchange))
    client.session[RPC_PAYLOAD] = {
        **SPEC["selection"],
        "mapped_directions": SAMPLE["mapped_directions"],
    }
    if fault == "quota":
        client._results.limits = replace(client._results.limits, size=2)
    result = await client.wait(sample["invocation_id"])
    assert result.delivery_status == expected
    assert (
        result.settlement_state == "COMPLETED"
        and result.effect_evidence == sample["effect_evidence"]
    )
    assert result.value == (123 if fault == "none" else None)
    assert actions.count("wait") == 1 and "invoke" not in actions
    assert all(item.closed for item in regions)
    assert actions.count("release") == len(regions) == int(fault not in ("quota", "timeout"))
    assert client._results.used == client._results.count == 0


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
@pytest.mark.parametrize("fault", ["close", "revoke", "exit", "disable"])
async def test_claim_is_scoped_to_original_call_and_session(monkeypatch, fault):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    kernel = Kernel()
    assert RESULTS == SAMPLE["extension"]

    def managed(name):
        return kernel._new_session(
            "service",
            name,
            name,
            False,
            mapping_offer=offer("reader"),
            payload_offer=SPEC["caller"],
            results=True,
        )

    session = managed("caller")
    peer = managed("other")
    domain = SimpleNamespace(
        peer=SimpleNamespace(exchange=AsyncMock()), state="ready", reaped=False
    )
    obj = ObjectRecord("o", "s", "p")
    kernel.objects["o"] = obj
    kernel.schemes["s"] = Scheme("s", "d", "test", "test/v1", frozenset({"run"}))
    handle = kernel.references.install(session, obj, {"run"})
    claim = SAMPLE["claim"].copy()
    key = claim["invocation"]
    call = Invocation(key, session, "o", "run", None, source=handle.handle_id)
    kernel.invocations[key] = call
    session.invocation_records += 1
    generation = session.hello[RPC_PAYLOAD]["admission_generation"]
    sent = {RPC_PAYLOAD: {**SAMPLE["provider_hint"], "admission_generation": generation}}
    ref = {**SAMPLE["wait"][REFERENCE], "admission_generation": generation}
    results = kernel.calls.results
    assert (
        results.accept(call, domain, obj, sent, Envelope("response", 1, {REFERENCE: ref})) is None
    )
    call.terminal.set()
    assert results.resolve(session, key) is call.frozen and obj.pins == 1
    for who, change, code in (
        (peer, {}, "INVALID_INVOCATION"),
        (session, {"reference": "wrong"}, "STALE_REFERENCE"),
        (session, {"handle": "forged"}, "INVALID_ARGUMENT"),
    ):
        with pytest.raises(KernelFault) as caught:
            await kernel.mappings.dispatch(who, Envelope("request", 3, {**claim, **change}))
        assert caught.value.code == code
    if fault == "revoke":
        handle.revoked_at = 1
        kernel.mappings.invalidate()
    if fault == "exit":
        domain.reaped = True
        kernel.mappings.invalidate()
    if fault == "disable":
        kernel.mappings.policy.disable(0)
        kernel.mappings.policy.configure("enable", None)
    if fault == "close":
        kernel.calls.remove_record(key)
    with pytest.raises(KernelFault):
        results.resolve(session, key)
    assert obj.pins == results.used == len(results.items) == 0
    await asyncio.gather(*kernel._maintenance)
    assert not kernel.errors
    if not domain.reaped:
        domain.peer.exchange.assert_awaited_once_with(SAMPLE["discard"], timeout=2)


async def test_lost_close_confirmation_cannot_replace_the_wait_receipt():
    from ghrah_kernel.client import RemoteError

    async def exchange(meta, *args, **kwargs):
        if meta["op"] == "invoke":
            return Envelope("response", 1, {"invocation_id": "invocation:12"})
        if meta["op"] == "close":
            raise ConnectionError
        if meta["op"] == "wait":
            return Envelope("response", 2, SAMPLE["wait"])
        raise ConnectionError

    caller = KernelClient(SimpleNamespace(exchange=exchange))
    caller.session[RPC_PAYLOAD] = {**SPEC["selection"], "mapped_directions": ["result"]}
    with pytest.raises(RemoteError) as caught:
        await caller.call("handle", "run", {})
    assert caught.value.code == "MAPPING_DELIVERY_UNKNOWN"
    assert caught.value.receipt.effect_evidence == "PROVIDER_REPORTED_EFFECT"
