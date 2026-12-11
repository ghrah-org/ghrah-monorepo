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
from test_shared_mapping_settlement import TRIAL, issue, status, wire

from ghrah_kernel.client import RemoteError
from ghrah_kernel.payloads import encode_payload

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="受管 Linux Shared Mapping 排空")


async def until_state(host, state):
    async with asyncio.timeout(2):
        while (current := await host.control.mapping_policy_status())["state"] != state:
            await asyncio.sleep(0.005)
    return current


async def test_installation_can_start_disabled_and_only_bootstrap_can_enable():
    env = {**TRIAL, "GHRAH_MAPPING_ADMISSION": "disabled", "GHRAH_SHARED_MAPPING_LEGACY": "1"}
    async with open_service_chain(kernel_env=env) as host:
        await mount_mapping(host)
        assert host.control.session["mapping_policy_version"] == 1
        assert "mapping_policy_version" not in host.observer.session
        assert "mapping_v2" not in host.observer.session
        legacy = await host.observer.open(_PATH)
        with pytest.raises(RemoteError, match="关闭新映射接纳") as denied:
            await host.observer._request(
                "map",
                handle=legacy,
                action="map",
                capacity=WINDOW_BYTES,
                payload=encode_payload({}),
            )
        assert denied.value.code == "MAPPING_ADMISSION_CLOSED"
        with pytest.raises(RemoteError) as unauthorized:
            await host.observer._request(
                "shared_mapping",
                operation="policy_configure",
                protocol_version=1,
                admin_cap=host.control.session["proc_handle"],
                mode="enable",
            )
        assert unauthorized.value.code == "ACCESS_DENIED"
        disabled = await host.control.mapping_policy_status()
        assert disabled["state"] == "disabled" and disabled["admission_generation"] is None
        enabled = await host.control.configure_mapping("enable")
        assert enabled["state"] == "enabled" and enabled["admission_generation"]
        reader = await host.start_service("reader", "mapping")
        request = await issue(host, reader)
        offered = await wire(host, reader, meta=request, body={}, take="view")
        await wire(host, reader, "close_view", reference=offered["reference"])
        assert await wire(
            host,
            reader,
            meta={
                "operation": "release",
                "reference": offered["reference"],
            },
        ) == {"released": True}


async def test_drain_rejects_new_admission_but_allows_window_progress_and_disposition():
    env = {**TRIAL, "GHRAH_SHARED_MAPPING_LEGACY": "1"}
    async with open_service_chain(kernel_env=env) as host:
        await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        snapshot = await issue(host, reader)
        sequence = await issue(host, reader, path=_PATH + "/stream", mapping_mode="window")
        first = await wire(host, reader, meta=sequence, body={}, take="view")
        producing = await wire(host, reader, "begin", meta=snapshot, body={"hold": True})
        await pending(host, 1)
        draining = await host.control.configure_mapping("disable", drain_timeout_ms=900)
        assert draining["state"] == "draining"
        with pytest.raises(RemoteError) as conflict:
            await host.control.configure_mapping("enable")
        assert conflict.value.code == "MAPPING_POLICY_CONFLICT"
        for fresh in (snapshot, sequence):
            assert await wire(host, reader, meta=fresh, body={}) == {
                "error": "MAPPING_ADMISSION_CLOSED"
            }
        info = await host.observer.call(host.observer.session["sys_handle"], "info", {})
        assert "mapping_v2" not in info
        with pytest.raises(RemoteError) as legacy:
            await host.observer._request(
                "map",
                handle=await host.observer.open(_PATH),
                action="map",
                capacity=WINDOW_BYTES,
                payload=encode_payload({}),
            )
        assert legacy.value.code == "MAPPING_ADMISSION_CLOSED"

        assert await wire(host, reader, meta={"operation": "cancel", "request_id": producing}) == {
            "cancelled": True
        }
        assert await wire(host, reader, "wait", request_id=producing) == {"error": "CANCELLED"}
        reference = first["reference"]
        assert await wire(host, reader, meta={"operation": "confirm", "reference": reference}) == {
            "claimed": True
        }
        await wire(host, reader, "close_view", reference=reference)
        assert await wire(host, reader, meta={"operation": "release", "reference": reference}) == {
            "released": True
        }
        assert (await status(host, reader, reference))["host_released"]
        following = await wire(
            host, reader, meta={"operation": "next", "transfer": first["transfer"]}, take="view"
        )
        assert following["offset"] == WINDOW_BYTES
        await wire(host, reader, "close_view", reference=following["reference"])
        await wire(host, reader, meta={"operation": "release", "reference": following["reference"]})
        assert await wire(
            host,
            reader,
            meta={
                "operation": "close_transfer",
                "transfer": first["transfer"],
            },
        ) == {"closed": True}
        ended = await until_state(host, "disabled")
        assert ended["reserved_bytes"] == 0 and not ended["drain_timed_out"]


async def test_drain_deadline_revokes_unfinished_and_reenable_isolates_old_generation():
    env = {
        **TRIAL,
        "GHRAH_MAPPING_DRAIN_MS": "300",
        "GHRAH_MAPPING_BYTES": str(3 * WINDOW_BYTES),
    }
    async with open_service_chain(kernel_env=env) as host:
        producer = await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        snapshot = await issue(host, reader)
        sequence = await issue(host, reader, path=_PATH + "/stream", mapping_mode="window")
        held = await wire(host, reader, meta=sequence, body={}, take="view")
        unclaimed = await wire(host, reader, meta=snapshot, body={})
        producing = await wire(
            host, reader, "begin", meta=snapshot, body={"hold": True, "retain_after_cancel": True}
        )
        queued = await wire(host, reader, "begin", meta=snapshot, body={})
        await pending(host, 2)
        await _wait_for_stat(host, "mapping_waiters", 1)
        before = time.monotonic()
        draining = await host.control.configure_mapping("disable", drain_timeout_ms=1000)
        assert before <= draining["drain_deadline"] <= time.monotonic() + 0.3
        repeated = await host.control.configure_mapping("disable", drain_timeout_ms=2000)
        assert repeated["drain_deadline"] == draining["drain_deadline"]
        ended = await until_state(host, "disabled")
        assert ended["drain_timed_out"] and ended["revoked_establishments"] == 3
        for request_id in (producing, queued):
            assert await wire(host, reader, "wait", request_id=request_id) == {
                "error": "MAPPING_DRAIN_TIMED_OUT"
            }
        retired = await status(host, reader, unclaimed["reference"])
        assert retired["host_released"] and not retired["host_delivered"]
        assert retired["end_reason"] == "MAPPING_DRAIN_TIMED_OUT"
        assert (await host.control.stats())["mapping_reserved_bytes"] == 2 * WINDOW_BYTES
        enabled = await host.control.configure_mapping("enable")
        assert enabled["admission_generation"] != draining["admission_generation"]
        after = await wire(host, reader, meta=sequence, body={}, take="view")
        assert after["transfer"] != held["transfer"] and after["offset"] == 0
        next_old = {"operation": "next", "transfer": held["transfer"]}
        assert await wire(host, reader, meta=next_old) == {"error": "STALE_REFERENCE"}
        reference = held["reference"]
        assert await wire(host, reader, meta={"operation": "confirm", "reference": reference}) == {
            "claimed": True
        }
        assert await wire(host, reader, meta={"operation": "release", "reference": reference}) == {
            "released": True
        }
        assert not (await status(host, reader, reference))["host_released"]
        await wire(host, reader, "close_view", reference=reference)
        await wire(host, reader, "close_view", reference=after["reference"])
        await wire(host, reader, meta={"operation": "release", "reference": after["reference"]})
        await host.control.call(
            producer["scheme_handles"]["mapping"], "probe", {"release_writer": True}
        )
        await _wait_for_stat(host, "mapping_reserved_bytes", 0)
        assert (await status(host, reader, reference))["host_released"]
        assert await wire(host, reader, meta=next_old) == {"error": "STALE_REFERENCE"}


async def test_shutdown_uses_drain_and_reports_lease_held_past_root_exit():
    async with open_service_chain(kernel_env=TRIAL) as host:
        await mount_mapping(host)
        reader = await host.start_service("reader", "mapping")
        offered = await wire(host, reader, meta=await issue(host, reader), body={}, take="child")
        try:
            await _wait_for_stat(host, "mapping_delivery_unknown", 1)
            report = await host.control.shutdown(drain_timeout_ms=75)
            mapping = report["shared_mapping"]
            assert mapping["state"] == "disabled" and mapping["drain_timed_out"]
            assert mapping["reserved_bytes"] == WINDOW_BYTES and report["children_reaped"]
            assert not report["clean"]
        finally:
            with suppress(ProcessLookupError):
                os.kill(offered["pid"], signal.SIGTERM)


async def test_shutdown_allows_releasing_existing_mapping_through_e1():
    env = {**TRIAL, "GHRAH_SHARED_MAPPING_LEGACY": "1"}
    async with open_service_chain(kernel_env=env) as host:
        await mount_mapping(host)
        reader = host.observer
        handle = await reader.open(_PATH)
        async with reader.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES):
            stopping = asyncio.create_task(host.control.shutdown(drain_timeout_ms=500))
            await until_state(host, "draining")
            with pytest.raises(RemoteError) as refused:
                async with reader.map_readonly(handle, "map", {}, capacity=WINDOW_BYTES):
                    pytest.fail("关停后接纳了新映射")
            assert refused.value.code == "MAPPING_ADMISSION_CLOSED"
        report = await stopping
        assert report["clean"]
        assert report["shared_mapping"]["reserved_bytes"] == 0
        assert not report["shared_mapping"]["drain_timed_out"]
