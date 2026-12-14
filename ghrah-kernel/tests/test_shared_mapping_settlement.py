# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import os
import signal
import sys
import time
from contextlib import suppress

import pytest
from _mechanism.bootstrap import open_service_chain
from test_mapping_capacity import _wait_for_stat
from test_shared_mapping import _PATH, WINDOW_BYTES, mount_mapping, pending

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="宿主租约验收依赖 Linux memfd")
TRIAL = {"GHRAH_SHARED_MAPPING": "1"}


async def wire(host, consumer, command="exchange", **fields):
    handle = consumer["scheme_handles"]["mapping"]
    return await host.control.call(handle, "probe", {"wire": {"command": command, **fields}})


async def issue(host, consumer, *, path=_PATH, **options):
    handle = await wire(host, consumer, "open", path=path)
    return {
        "operation": "create",
        "handle": handle,
        "action": "map",
        "capacity": WINDOW_BYTES,
        "mapping_mode": "snapshot",
        **options,
    }


async def status(host, consumer, reference):
    return await wire(host, consumer, meta={"operation": "query", "reference": reference})


async def test_wire_window_waits_for_host_release_even_after_sdk_return():
    async with open_service_chain(kernel_env=TRIAL) as host:
        await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        other = await host.start_service("other", "mapping")
        request = await issue(host, reader, path=_PATH + "/stream", mapping_mode="window")
        first = await wire(host, reader, meta=request, body={}, take="view")
        reference, transfer = first["reference"], first["transfer"]
        next_window = {"operation": "next", "transfer": transfer}
        returned = {"operation": "release", "reference": reference}
        assert first["offset"] == first["first_byte"] == 0 and first["eof"] is False
        assert await wire(host, other, meta=next_window) == {"error": "ACCESS_DENIED"}
        assert await status(host, other, reference) == {"error": "ACCESS_DENIED"}
        assert await wire(host, reader, meta=next_window) == {"error": "MAPPING_WINDOW_BUSY"}
        assert await wire(host, reader, meta=returned) == {"released": True}
        assert await wire(host, reader, meta=returned) == {"released": False}
        held = await status(host, reader, reference)
        assert held["host_delivered"] and held["sdk_returned"]
        assert not held["host_released"] and not held["sdk_confirmed"]
        assert held["reserved_bytes"] == WINDOW_BYTES
        assert await wire(host, reader, meta=next_window) == {"error": "MAPPING_WINDOW_BUSY"}
        await wire(host, reader, "close_view", reference=reference)
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)
        finished = await status(host, reader, reference)
        assert finished["host_released"] and finished["end_reason"] == "returned"
        assert finished["release_evidence"] == "host_lease_closed"
        assert await status(host, other, reference) == {"error": "ACCESS_DENIED"}

        window_id = await wire(host, reader, "begin", meta=next_window)
        # 在生产、等待领取和持有期间，其他 E1 请求均不得取得本传输的窗口名额。
        assert await wire(host, reader, meta=next_window) == {"error": "MAPPING_WINDOW_BUSY"}
        window = await wire(host, reader, "wait", request_id=window_id)
        assert window["offset"] == WINDOW_BYTES and window["version"] == first["version"]
        assert await wire(host, reader, meta=next_window) == {"error": "MAPPING_WINDOW_BUSY"}
        closing = {"operation": "close_transfer", "transfer": transfer}
        assert await wire(host, reader, meta=closing) == {"closed": True}
        assert await wire(host, reader, meta=closing) == {"closed": False}
        assert await wire(host, reader, meta=next_window) == {"error": "STALE_REFERENCE"}
        assert (await status(host, reader, window["reference"]))["host_released"]


async def test_wire_bounded_admission_and_establishment_timeouts():
    limits = {
        **TRIAL,
        "GHRAH_MAPPING_SNAPSHOT_BYTES": str(WINDOW_BYTES),
        "GHRAH_MAPPING_PRODUCER_BYTES": str(WINDOW_BYTES),
        "GHRAH_MAPPING_RECEIVER_BYTES": str(WINDOW_BYTES),
        "GHRAH_MAPPING_ESTABLISH_MS": "800",
    }
    async with open_service_chain(kernel_env=limits) as host:
        await mount_mapping(host)
        another_producer = await host.start_service("another-producer", "mapping")
        another_path = _PATH + "-second"
        await host.mount(another_path, another_producer, "mapping")
        reader = await host.start_service("reader", "mapping")
        peer = await host.start_service("peer-reader", "mapping")
        request = await issue(host, reader)
        assert await wire(
            host, reader, meta={**request, "capacity": WINDOW_BYTES + 1}, body={}
        ) == {"error": "MAPPING_QUOTA_EXCEEDED"}
        assert (await host.control.stats())["mapping_reserved_bytes"] == 0

        # 一笔生产占用生产域额度，也为接收域预留。其它域组合仍可进展。
        slow = await wire(host, reader, "begin", meta=request, body={"hold": True})
        await pending(host, 1)
        same_producer = await issue(host, peer, deadline=time.monotonic() + 0.5)
        same_receiver = await issue(host, reader, path=another_path)
        blocked = await wire(host, peer, "begin", meta=same_producer, body={})
        also_blocked = await wire(host, reader, "begin", meta=same_receiver, body={})
        await _wait_for_stat(host, "mapping_waiters", 2)
        independent = await issue(host, peer, path=another_path)
        offered = await wire(host, peer, meta=independent, body={}, take="view")
        await wire(host, peer, "close_view", reference=offered["reference"])
        await wire(host, peer, meta={"operation": "release", "reference": offered["reference"]})
        cancel = {"operation": "cancel", "request_id": also_blocked}
        assert await wire(host, reader, meta=cancel) == {"cancelled": True}
        assert await wire(host, reader, meta=cancel) == {"cancelled": False}
        assert await wire(host, reader, "wait", request_id=also_blocked) == {"error": "CANCELLED"}
        assert await wire(host, reader, "wait", request_id=slow) == {"error": "TIMED_OUT"}
        assert await wire(host, peer, "wait", request_id=blocked) == {"error": "TIMED_OUT"}
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)
        assert (await host.control.stats())["mapping_waiters"] == 0

        offer = await wire(host, reader, meta=request, body={})
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)
        expired = await status(host, reader, offer["reference"])
        assert expired["host_released"] and not expired["host_delivered"]
        assert expired["end_reason"] == "TIMED_OUT"


@pytest.mark.parametrize("limit", ["GHRAH_MAPPING_BYTES", "GHRAH_MAPPING_SESSION_BYTES"])
async def test_wire_shared_and_session_credit_restored_by_host_release(limit):
    async with open_service_chain(kernel_env={**TRIAL, limit: str(WINDOW_BYTES)}) as host:
        await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        peer = (
            await host.start_service("peer-reader", "mapping")
            if limit == "GHRAH_MAPPING_BYTES"
            else reader
        )
        request = await issue(host, reader)
        offered = await wire(host, reader, meta=request, body={}, take="view")
        queued = await wire(host, peer, "begin", meta=await issue(host, peer), body={})
        await _wait_for_stat(host, "mapping_waiters", 1)
        await wire(host, reader, "close_view", reference=offered["reference"])
        assert await wire(
            host, reader, meta={"operation": "release", "reference": offered["reference"]}
        ) == {"released": True}
        next_offer = await wire(host, peer, "wait", request_id=queued)
        assert next_offer["reference"] != offered["reference"]
        assert await wire(host, peer, meta={"operation": "cancel", "request_id": queued}) == {
            "cancelled": True
        }
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)


async def test_wire_caller_disconnect_and_root_exit_keep_inherited_host_lease():
    async with open_service_chain(kernel_env=TRIAL) as host:
        await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        request = await issue(host, reader)
        offered = await wire(host, reader, meta=request, body={}, take="child")
        try:
            await _wait_for_stat(host, "mapping_delivery_unknown", 1)
            await wire(host, reader, "disconnect")
            assert (await host.control.stats())["mapping_reserved_bytes"] == WINDOW_BYTES
            stopped = await host.control.kill(reader["domain_id"])
            assert stopped["reaped"]
            assert (await host.control.stats())["mapping_reserved_bytes"] == WINDOW_BYTES
        finally:
            with suppress(ProcessLookupError):
                os.kill(offered["pid"], signal.SIGTERM)
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)


async def test_wire_provider_disconnect_reclaims_only_after_writer_stops():
    async with open_service_chain(kernel_env=TRIAL) as host:
        producer = await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        request = await issue(host, reader)
        reading = await wire(host, reader, "begin", meta=request, body={"hold": True})
        async with asyncio.timeout(2):
            while not await host.control.call(producer["scheme_handles"]["mapping"], "probe", {}):
                await asyncio.sleep(0.01)
        await host.control.kill(producer["domain_id"])
        reply = await wire(host, reader, "wait", request_id=reading)
        assert reply["error"] in {"PROVIDER_UNAVAILABLE", "STALE_REFERENCE"}
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)


async def test_wire_cancel_keeps_credit_while_provider_retains_write_view():
    async with open_service_chain(kernel_env=TRIAL) as host:
        producer = await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        request = await issue(host, reader)
        reading = await wire(
            host, reader, "begin", meta=request, body={"hold": True, "retain_after_cancel": True}
        )
        probe = producer["scheme_handles"]["mapping"]
        async with asyncio.timeout(2):
            while not await host.control.call(probe, "probe", {}):
                await asyncio.sleep(0.01)
        assert await wire(host, reader, meta={"operation": "cancel", "request_id": reading}) == {
            "cancelled": True
        }
        assert await wire(host, reader, "wait", request_id=reading) == {"error": "CANCELLED"}
        stats = await host.control.stats()
        assert stats["pending_mappings"] == 0
        assert stats["mapping_producing_bytes"] == WINDOW_BYTES
        assert stats["mapping_awaiting_host_release_bytes"] == WINDOW_BYTES
        await host.control.call(probe, "probe", {"release_writer": True})
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)
