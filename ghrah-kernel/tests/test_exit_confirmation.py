# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""协商的退出确认只移除已消费的进程历史，不影响去重与尚存的使用者。"""

import asyncio
import gc
import os
import sys
import weakref
from pathlib import Path

import pytest
from _mechanism.bootstrap import ENTRY_ENV, open_service_chain, open_supervised_chain
from _mechanism.contracts import SERVICE_SCHEMES, mechanism_catalog
from test_process_snapshot import connected
from test_references import denied
from test_shared_mapping import mount_mapping
from test_shared_mapping_settlement import TRIAL, issue, status, wire

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.process_reconciliation import EXIT_ACK, ExitConfirmations, Launch
from ghrah_kernel.protocol import ErrorRecord


def identity(record):
    return {key: record[key] for key in ("domain_id", "service_key", "spawn_key")}


async def confirm(client, record):
    return await client.call(client.session["proc_handle"], "ack_exit", record)


@pytest.fixture
async def kernel(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", ENTRY_ENV["PYTHONPATH"])
    instance = Kernel(launch_catalog=mechanism_catalog())
    try:
        yield instance
    finally:
        await instance.aclose()
        assert not instance.errors


async def test_ack_requires_exact_identity_reap_and_negotiated_manager(kernel):
    async with (
        connected(kernel, exit_ack=True) as admin,
        connected(kernel) as old,
        connected(kernel, exit_ack=True, role="observer") as observer,
    ):
        assert admin.exit_ack_enabled and admin.session[EXIT_ACK] is True
        assert not observer.exit_ack_enabled and EXIT_ACK not in observer.session
        assert not old.exit_ack_enabled
        first = await admin.spawn("one", "ability", spawn_key="key")
        second = await admin.spawn("two", "ability", spawn_key="key")
        fields = identity(first)
        await denied(confirm(admin, fields), "EXIT_BUSY")
        await denied(confirm(admin, fields | {"extra": True}), "INVALID_ARGUMENT")
        await denied(confirm(admin, {"service_key": "one"}), "INVALID_ARGUMENT")
        await denied(confirm(admin, fields | {"spawn_key": 1}), "INVALID_ARGUMENT")
        await denied(confirm(old, fields), "ACCESS_DENIED")
        terminal = await admin.kill(first["domain_id"])
        await denied(confirm(admin, fields | {"service_key": "two"}), "STALE_REFERENCE")
        await denied(confirm(admin, fields | {"domain_id": "not-here"}), "NOT_FOUND")
        assert len((await admin.process_snapshot())["domains"]) == 2
        assert kernel.stats()["domains_unconfirmed"] == 1
        assert await confirm(admin, fields) == {**fields, "confirmed": True}
        after = await admin.process_snapshot()
        assert [item["domain_id"] for item in after["domains"]] == [second["domain_id"]]
        assert len((await old.process_snapshot())["domains"]) == 2
        assert await confirm(admin, fields) == {**fields, "confirmed": True}
        assert (await admin.process_snapshot())["revision"] == after["revision"]
        await denied(confirm(admin, fields | {"spawn_key": "other"}), "STALE_REFERENCE")
        for action in (admin.kill, admin.status, admin.wait_domain):
            status = await action(first["domain_id"])
            assert status["reaped"] and status["exit_code"] == terminal["exit_code"]
        await denied(admin.spawn("one", "ability", spawn_key="key"), "DOMAIN_RETIRED")
        for kind, changes in [
            ("namespace", {}),
            ("ability", {"entry_key": "other"}),
            ("ability", {"fixture": "other"}),
        ]:
            await denied(
                admin.spawn("one", kind, spawn_key="key", **changes), "REGISTRATION_CONFLICT"
            )
        assert not (await admin.status(second["domain_id"]))["reaped"]


async def test_policy_settlement_precedes_exit_and_old_observation_remains_closable():
    async with open_service_chain(exit_ack=True) as host:
        client, admin = host.observer, host.control
        record = host.services["tools"]
        handle = await client.open("/scheme/ability/main")
        call = await client.invoke(
            handle, "delay", {"gate": "delayed", "ignore_cancel": True}, timeout_ms=100
        )
        initial = await client.wait(call)
        assert initial.policy_action_required and initial.settlement_state == "TIMED_OUT"
        terminal = await admin.kill(record["domain_id"])
        await denied(confirm(admin, identity(record)), "EXIT_BUSY")
        exits = ExitConfirmations(admin)
        exits.cleaned(Launch(record["service_key"], record["spawn_key"]), terminal)
        # 模拟冻结快照没有看到随后到达的裁定，内核仍须拒绝提前确认。
        await exits.flush({"domains": [terminal], "policy_requests": []})
        assert not exits.pending[record["domain_id"]].submitted
        (request,) = (await admin.process_snapshot())["policy_requests"]
        assert request["invocation_id"] == call
        await admin.ack_policy(request, "stale")
        await exits.finish()
        assert not exits.pending
        await denied(client.dup(handle), "STALE_REFERENCE")
        await denied(client.invoke(handle, "echo", {}), "STALE_REFERENCE")
        await client.close(handle)
        late = await client.wait(call)
        assert late.settlement_state == initial.settlement_state
        assert late.effect_evidence == initial.effect_evidence
        assert late.delivery_status == "STALE_REFERENCE"
        await client.close(call)
        assert (await admin.status(record["domain_id"]))["exit_code"] == terminal["exit_code"]
    assert not host.final_report["errors"]


async def test_supervisor_lost_ack_replays_without_restarting(monkeypatch):
    async with open_supervised_chain(exit_ack=True, monitor=False) as host:
        admin, supervisor = host.control, host.supervisor
        original = admin.call
        submitted = []

        async def lose_once(handle, action, arguments):
            receipt = await original(handle, action, arguments)
            if action == "ack_exit":
                submitted.append(arguments)
                if len(submitted) == 1:
                    raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "确认已提交"))
            return receipt

        monkeypatch.setattr(admin, "call", lose_once)
        old = host.services["tools"]
        await supervisor.stop_service("tools")
        await supervisor.reconcile()
        assert submitted == [identity(old)] * 2
        assert (await admin.stats())["domains_confirmed"] == 1
        assert len((await admin.process_snapshot())["domains"]) == 2
        assert (await supervisor.start_service("tools"))["kernel"]["domain_id"] != old["domain_id"]
        await supervisor.reconcile()
        assert len(submitted) == 2
    assert host.control.shutdown_report["clean"]
    assert host.control.shutdown_report["domain_count"] == 4
    assert not host.final_report["errors"]


@pytest.mark.skipif(sys.platform != "linux", reason="宿主租约验证使用 Linux memfd")
async def test_readable_mapping_outlives_producer_exit_until_reader_releases():
    async with open_service_chain(exit_ack=True, kernel_env=TRIAL) as host:
        admin = host.control
        producer = await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        request = await issue(host, reader)
        first = await wire(host, reader, meta=request, body={}, take="view")
        ref = first["reference"]
        await admin.kill(producer["domain_id"])
        await confirm(admin, identity(producer))
        assert not (await status(host, reader, ref))["host_released"]
        held = await admin.stats()
        assert held["mapping_reserved_bytes"] > 0
        assert held["domains_confirmed"] == 1 and held["domain_history"] == 0
        await wire(host, reader, "close_view", reference=ref)
        async with asyncio.timeout(3):
            while not (await status(host, reader, ref))["host_released"]:
                await asyncio.sleep(0.01)
        released = await admin.stats()
        assert released["mapping_reserved_bytes"] == 0
        assert released["domain_history"] == 1
    assert not host.final_report["errors"]


async def test_equal_batches_release_heavy_records_and_preserve_shutdown_totals(kernel):
    async with connected(kernel, exit_ack=True) as admin:
        exits = ExitConfirmations(admin)
        base = kernel.stats()
        retired = []
        descriptors = Path("/proc/self/fd")
        samples = []
        for batch in range(3):
            for index in range(12):
                key = f"{batch}-{index}"
                record = await admin.spawn("worker", "ability", spawn_key=key)
                ref = record["domain_id"]
                domain = kernel.processes.get(ref)
                retired.extend(
                    weakref.ref(obj)
                    for obj in (domain, domain.peer, domain.monitor, domain.process)
                )
                del domain
                roots = await admin.register(ref, SERVICE_SCHEMES["ability"], "initial")
                result = await admin.kill(ref)
                for handle in roots["scheme_handles"].values():
                    await admin.close(handle)
                exits.cleaned(Launch("worker", key), result)
                await exits.flush(await admin.process_snapshot())
            async with asyncio.timeout(3):
                while kernel.stats()["domain_records"] or len(kernel._connections) > 1:
                    await asyncio.sleep(0.01)
            assert not (await admin.process_snapshot())["domains"]
            gc.collect()
            assert all(item() is None for item in retired)
            counters = kernel.stats()
            for name in ("domain_history", "domains_confirmed", "spawn_keys", "domains_reaped"):
                assert counters[name] == (batch + 1) * 12
            for name in (
                "domain_records",
                "domains_unconfirmed",
                "enrollments",
                "schemes",
                "reference_records",
                "sessions",
                "connections",
                "snapshot_views",
                "handles",
                "objects",
            ):
                assert counters[name] == base[name], name
            if descriptors.exists():
                samples.append(len(os.listdir(descriptors)))
        if samples:
            assert max(samples) - min(samples) <= 1
        await denied(admin.spawn("worker", "ability", spawn_key="0-0"), "DOMAIN_RETIRED")
        current = await admin.spawn("last", "ability", spawn_key="last")
        shutdown = await admin.shutdown(domain_order=[current["domain_id"], ref])
        assert shutdown["domain_count"] == 37 and shutdown["domains_truncated"]
        assert len(shutdown["domains"]) == 32 and shutdown["clean"]
        assert shutdown["children_reaped"] and not shutdown["unfinished"]
        assert [d["domain_id"] for d in shutdown["domains"][:2]] == [current["domain_id"], ref]
        assert shutdown["stats"]["domains_reaped"] == 37
        assert len(kernel.report()["domains"]) == 37


@pytest.mark.parametrize("raises", [True, False])
async def test_shutdown_failure_is_not_hidden_by_previously_confirmed_domains(
    kernel, monkeypatch, raises
):
    admin = kernel._new_session("bootstrap", None, "init", False, exit_ack=True)
    done = await kernel.processes.spawn("worker", "ability", "first")
    await kernel.processes.kill(done["domain_id"])
    kernel.processes.acknowledge_exit(admin, identity(done))
    live = await kernel.processes.spawn("worker", "ability", "second")

    async def fail(reference, **kwargs):
        assert reference == live["domain_id"]
        if raises:
            raise RuntimeError("无法回收")
        return kernel.processes.status(reference)

    with monkeypatch.context() as patch:
        patch.setattr(kernel.processes, "kill", fail)
        report = await kernel.shutdown.request(
            admin, {"admin_cap": admin.hello["proc_handle"], "mode": "now"}
        )
    assert report["domain_count"] == 2 and not report["domains_truncated"]
    assert not report["clean"] and not report["children_reaped"]
    assert [item["domain_id"] for item in report["unfinished"]] == [live["domain_id"]]
    assert report["stats"]["domains_reaped"] == report["stats"]["domains_live"] == 1


async def test_frozen_page_stays_immutable_and_long_history_fits_shutdown(kernel):
    import base64

    from test_process_snapshot import fetch, view_id

    from ghrah_kernel.payloads import decode_payload

    async with connected(kernel, exit_ack=True) as admin:
        for index in range(2):
            record = await admin.spawn("long", "ability", spawn_key=str(index) + "x" * 38_000)
            await admin.kill(record["domain_id"])
        view = view_id(admin)
        page = await fetch(admin, view=view, offset=0)
        assert not page["done"]
        await confirm(admin, identity(record))
        data = bytearray(base64.b64decode(page["data"]))
        while not page["done"]:
            page = await fetch(admin, view=view, offset=len(data))
            data.extend(base64.b64decode(page["data"]))
        await fetch(admin, release=view)
        assert len(decode_payload(data)["domains"]) == 2
        assert len((await admin.process_snapshot())["domains"]) == 1
        report = await admin.shutdown()
        assert report["clean"] and report["domain_count"] == 2
        assert report["domains_truncated"] and len(report["domains"]) == 1


async def test_registration_replay_tracks_owner_and_never_recreates_roots(kernel):
    async with connected(kernel, exit_ack=True) as owner, connected(kernel) as other:
        record = await owner.spawn("one", "ability", spawn_key="key")
        domain = record["domain_id"]
        specs = SERVICE_SCHEMES["ability"]
        receipt = await owner.register(domain, specs, "initial")
        await denied(other.register(domain, specs, "initial"), "REGISTRATION_CONFLICT")
        terminal = await owner.kill(domain)
        await denied(other.register(domain, specs, "initial"), "DOMAIN_RETIRED")
        await denied(owner.register(domain, specs, "different"), "DOMAIN_RETIRED")
        await denied(owner.register(domain, specs[:1], "initial"), "DOMAIN_RETIRED")
        roots = receipt["scheme_handles"]
        for handle in roots.values():
            await owner.close(handle)
        before = kernel.stats()["handles"]
        replay = await owner.register(domain, specs, "initial")
        assert replay["reaped"] and replay["state"] == terminal["state"]
        assert replay["scheme_handles"] == roots
        assert kernel.stats()["handles"] == before
        await confirm(owner, identity(record))
        await denied(owner.register(domain, specs, "initial"), "DOMAIN_RETIRED")
