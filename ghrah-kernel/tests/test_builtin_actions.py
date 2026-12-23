# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""从管理连接调用每个内置动作，独立核对授权、结算、效果与交付。"""

import asyncio
import base64
import os

import pytest
from _mechanism.bootstrap import ENTRY_ENV
from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog
from test_process_snapshot import connected, view_id
from test_references import denied

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel.events import Events
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel.tables import KernelFault
from ghrah_kernel.payloads import encode_payload

# 测试独立列出预期的成功样本，不从内核声明反推应该覆盖的动作。
PROC, SYS, TIME = "kernel.proc", "kernel.sys", "kernel.time"
DOMAIN = {"domain": "domain:missing"}
SPAWN = {"service_key": "tools", "kind": "ability", "spawn_key": "first"}
EXIT = {"service_key": "tools", "spawn_key": "first", "domain_id": "domain:missing"}
POLICY = {"invocation_id": "invocation:missing", "domain_id": "domain:missing", "decision": "keep"}
SAMPLES = {
    (PROC, "spawn"): SPAWN,
    (PROC, "status"): DOMAIN,
    (PROC, "wait"): DOMAIN,
    (PROC, "drain"): DOMAIN,
    (PROC, "retire"): DOMAIN,
    (PROC, "kill"): DOMAIN,
    (PROC, "snapshot"): {},
    (PROC, "ack_exit"): EXIT,
    (PROC, "ack_policy"): POLICY,
    (SYS, "info"): {},
    (SYS, "stats"): {},
    (TIME, "now"): {},
    (TIME, "create_timer"): {"milliseconds": 3000},
    (TIME, "cancel_timer"): {"handle": "handle:missing"},
}
READS = {
    (PROC, "status"),
    (PROC, "wait"),
    (PROC, "snapshot"),
    (SYS, "info"),
    (SYS, "stats"),
    (TIME, "now"),
}


@pytest.fixture
async def kernel(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", ENTRY_ENV["PYTHONPATH"])
    instance = Kernel(launch_catalog=mechanism_catalog(), version="builtin-test")
    try:
        yield instance
    finally:
        await instance.aclose()
        assert not instance.errors


def handle(client, scheme):
    return client.session[{PROC: "proc_handle", SYS: "sys_handle", TIME: "time_handle"}[scheme]]


async def receipt(client, pair, arguments, *, code=None, raw=False):
    scheme, action = pair
    cap = handle(client, scheme)
    if raw:
        request = await client._request("invoke", handle=cap, action=action, payload=arguments)
        ref = request.meta["invocation_id"]
    else:
        ref = await client.invoke(cap, action, arguments)
    try:
        result = await client.wait(ref)
        assert result.invocation_id == ref and result.dispatch_fact == "DISPATCHED"
        assert result.delivery_status == "DELIVERED" and not result.policy_action_required
        if code is not None:
            assert result.error and result.error.code == code, result
            assert result.settlement_state == "FAILED" and result.value is None
        else:
            assert result.settlement_state == "COMPLETED" and result.error is None, result
        expected = "NO_EFFECT" if code or pair in READS else "EFFECT"
        assert result.effect_evidence == "PROVIDER_REPORTED_" + expected, result
        return result.value
    finally:
        await client.close(ref)


async def test_builtin_inventory_and_legacy_grants(kernel):
    declared = [(s.name, action) for s in kernel.schemes.values() for action in s.actions]
    assert len(declared) == len(SAMPLES) and set(declared) == SAMPLES.keys()
    async with connected(kernel, legacy=True) as client:
        session = kernel.sessions[client.session["session_id"]]
        assert session.handles[handle(client, PROC)].actions == {
            action for scheme, action in SAMPLES if scheme == PROC and action != "ack_exit"
        }
        assert session.handles[handle(client, SYS)].actions == {"info"}
        await denied(client.invoke(handle(client, PROC), "ack_exit", []), "ACCESS_DENIED")
        await denied(client.invoke(handle(client, SYS), "stats", []), "ACCESS_DENIED")
        await denied(client.invoke(handle(client, SYS), "now", {}), "ACCESS_DENIED")
        assert not kernel.invocations


@pytest.mark.parametrize("pair", SAMPLES, ids=lambda pair: ".".join(pair))
async def test_every_action_rejects_unknown_fields_and_wrong_shapes_without_effect(kernel, pair):
    async with connected(kernel, exit_ack=True, diagnostics=True) as client:
        sample = SAMPLES[pair]
        bad = [None, False, [], 0, "", dict(sample, unknown=True)]
        for key in sample:
            bad.extend(
                [
                    {k: v for k, v in sample.items() if k != key},
                    {**sample, key: []},
                    {**sample, key: True},
                ]
            )
        for args in bad:
            await receipt(client, pair, args, code="INVALID_ARGUMENT")
        assert not kernel.events.records and not kernel.processes.domains
        assert not kernel.policy_decisions and kernel.stats()["snapshot_views"] == 0


@pytest.mark.parametrize(
    "pair,bad",
    [((TIME, "create_timer"), {"milliseconds": value}) for value in (-1, 3001, 1.0, "1", None)]
    + [
        ((TIME, "cancel_timer"), {"handle": ""}),
        ((PROC, "spawn"), {**SPAWN, "entry_key": ""}),
        ((PROC, "spawn"), {**SPAWN, "fixture": None}),
        ((PROC, "spawn"), {**SPAWN, "kind": ""}),
        ((PROC, "status"), {"domain": ""}),
        ((PROC, "ack_policy"), {**POLICY, "decision": "retry"}),
        ((PROC, "snapshot"), {"release": None}),
    ]
    + [
        ((PROC, action), dict(DOMAIN, timeout_ms=value))
        for action, limit in (("drain", 500), ("wait", 1000))
        for value in (-1, limit + 1, False, 0.0, "1", None)
    ],
)
async def test_ranges_checked_before_resource_lookup(kernel, pair, bad):
    async with connected(kernel) as client:
        await receipt(client, pair, bad, code="INVALID_ARGUMENT")


@pytest.mark.parametrize(
    "body",
    [None, b"", b"\xff", b"{", b"[" * 1200 + b"]" * 1200, rb'{"milliseconds":-1,"milliseconds":0}'],
)
async def test_malformed_builtin_bytes_do_not_create_timers(kernel, body):
    async with connected(kernel) as client:
        await receipt(client, (TIME, "create_timer"), body, raw=True, code="INVALID_ARGUMENT")
        assert not kernel.events.records


async def test_create_timer_missing_budget_keeps_failure_receipt(kernel):
    async with connected(kernel) as client:
        with pytest.raises(RemoteError) as failed:
            await client.call(handle(client, TIME), "create_timer", {})
        assert failed.value.code == "INVALID_ARGUMENT"
        result = failed.value.receipt
        assert result.settlement_state == "FAILED" and result.delivery_status == "DELIVERED"
        assert result.effect_evidence == "PROVIDER_REPORTED_NO_EFFECT"
        assert not kernel.events.records and not kernel.errors


async def process_success(client, pair):
    action = pair[1]
    if action == "snapshot":
        facts = await receipt(client, pair, {})
        assert facts == {"domains": [], "policy_requests": [], "revision": 0}
        view = view_id(client)
        page = await receipt(client, pair, {"view": view, "offset": 0})
        assert page["view"] == view and page["done"]
        assert base64.b64decode(page["data"]) == encode_payload(facts)
        assert await receipt(client, pair, {"release": view}) == {}
        return
    if action == "spawn":
        created = await receipt(client, pair, SPAWN)
        retry = await receipt(client, pair, dict(SPAWN, fixture="normal", entry_key=None))
        assert created["domain_id"] == retry["domain_id"]
        assert created["spawn_key"] == "first" and not created["reaped"]
        return

    ref = (await client.spawn("tools", "ability", spawn_key="first"))["domain_id"]
    registered = await client.register(ref, SERVICE_SCHEMES["ability"], "initial")
    if action == "ack_exit":
        assert (await client.kill(ref))["reaped"]
        identity = dict(EXIT, domain_id=ref)
        assert await receipt(client, pair, identity) == {**identity, "confirmed": True}
        return
    if action == "ack_policy":
        root = registered["scheme_handles"]["ability"]
        call = await client.invoke(
            root, "delay", {"gate": "blocked", "ignore_cancel": True}, timeout_ms=200
        )
        timeout = await client.wait(call)
        assert timeout.settlement_state == "TIMED_OUT" and timeout.policy_action_required
        assert timeout.dispatch_fact == "DISPATCHED" and timeout.effect_evidence == "UNKNOWN"
        await client.close(call)
        args = dict(POLICY, invocation_id=call, domain_id=ref)
        decision = await receipt(client, pair, args)
        assert decision["status"] == "acked" and args.items() <= decision.items()
        assert not (await client.process_snapshot())["policy_requests"]
        return
    result = await receipt(client, pair, {"domain": ref})
    assert result["domain_id"] == ref
    assert result["reaped"] is (action == "kill")
    assert (
        result["state"]
        == {
            "wait": "ready",
            "status": "ready",
            "drain": "draining",
            "kill": "stopped",
            "retire": "stopped",
        }[action]
    )
    if action in ("wait", "status", "drain"):
        assert result["inflight"] == 0
    if action == "drain":
        assert result["drained"]


@pytest.mark.parametrize("pair", SAMPLES, ids=lambda pair: ".".join(pair))
async def test_success_receipt_for_each_builtin(kernel, pair):
    async with connected(kernel, exit_ack=True, diagnostics=True) as client:
        scheme, action = pair
        if scheme == PROC:
            await process_success(client, pair)
        elif scheme == SYS:
            result = await receipt(client, pair, {})
            assert result["kernel_pid"] == os.getpid() and result["version"] == "builtin-test"
            assert ("domains_live" in result) is (action == "stats")
            assert len(result["implemented_abi"]) == 14
        elif action == "now":
            clock = asyncio.get_running_loop().time
            before = clock()
            assert before <= (await receipt(client, pair, {}))["monotonic"] <= clock()
        elif action == "create_timer":
            timer = await receipt(client, pair, {"milliseconds": 0})
            assert timer["due"] <= asyncio.get_running_loop().time()
            ref = timer["handle_id"]
            assert (await client.wait_item(ref, kind="timer"))["event"]["status"] == "FIRED"
            await client.close(ref)
        else:
            ref = await client.create_timer(3000)
            assert await receipt(client, pair, {"handle": ref}) == {"terminal": "CANCELLED"}
            assert (await client.wait_item(ref, kind="timer"))["event"]["status"] == "CANCELLED"
            await client.close(ref)


async def test_wait_timeout_does_not_settle_or_predict_effect(kernel):
    async with connected(kernel) as client:
        session = kernel.sessions[client.session["session_id"]]
        cap = handle(client, TIME)
        obj = kernel.objects[session.handles[cap].object_id]
        async with obj.invoke_lock:
            ref = await client.invoke(cap, "create_timer", {"milliseconds": 3000})
            with pytest.raises(RemoteError) as failed:
                await client.wait(ref, timeout_ms=0)
            assert failed.value.code == "WAIT_TIMEOUT" and failed.value.receipt is None
            assert not kernel.events.records
        result = await client.wait(ref)
        assert result.settlement_state == "COMPLETED" and result.delivery_status == "DELIVERED"
        assert result.effect_evidence == "PROVIDER_REPORTED_EFFECT"
        timer = result.value["handle_id"]
        assert timer in kernel.events.records
        await client.close(timer)
        await client.close(ref)


async def test_restricted_handle_refuses_before_decoding(kernel):
    async with connected(kernel) as client:
        cap = (await client.dup(handle(client, TIME), actions=["now"]))["handle_id"]
        await denied(
            client._request("invoke", handle=cap, action="create_timer", payload=b"{"),
            "ACCESS_DENIED",
        )
        assert not kernel.invocations and not kernel.events.records


async def test_failure_after_timer_installation_preserves_uncertainty(monkeypatch):
    create = Events.create_timer

    def fail_after_creation(*args):
        create(*args)
        raise KernelFault("PROVIDER_UNAVAILABLE", "定时器创建后丢失回执")

    monkeypatch.setattr(Events, "create_timer", fail_after_creation)
    kernel = Kernel()
    try:
        async with connected(kernel) as client:
            with pytest.raises(RemoteError) as failed:
                await client.create_timer(3000)
            assert failed.value.code == "PROVIDER_UNAVAILABLE"
            result = failed.value.receipt
            assert result.dispatch_fact == "DISPATCHED" and result.effect_evidence == "UNKNOWN"
            assert result.settlement_state == "FAILED" and result.delivery_status == "DELIVERED"
            assert len(kernel.events.records) == 1
    finally:
        await kernel.aclose()
        assert not kernel.errors
