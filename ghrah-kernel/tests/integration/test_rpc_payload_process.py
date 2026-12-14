# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立 Kernel 在最终等待信封超限时仍能交付执行证据。"""

import asyncio
import sys

import pytest
from _runtime_host import open_runtime

from ghrah_kernel.client import RemoteError


@pytest.mark.parametrize("mode", ["threaded", "nonblocking"])
async def test_wait_delivery_preserves_execution_across_frame_boundary(mode, monkeypatch, capfd):
    monkeypatch.setenv("GHRAH_KERNEL_IPC", mode)
    async with open_runtime() as host:
        client = host.observer
        handle = await client.open("/service")
        for count, size in enumerate((64_000, 65_300, 65_537), start=1):
            invocation = await client.invoke(handle, "effect", {"result_bytes": size})
            target = {"kind": "invocation", "reference": invocation}
            targets = [{"kind": "system", "reference": client.session["system_events"]}, target]
            first, multi = await asyncio.gather(client.wait(invocation), client.wait_any(targets))
            assert await client.wait(invocation) == first
            assert first.invocation_id == multi["invocation_id"] == invocation
            assert multi["target"] == target
            assert first.dispatch_fact == multi["dispatch_fact"] == "DISPATCHED"
            assert first.effect_evidence == multi["effect_evidence"] == "PROVIDER_REPORTED_EFFECT"
            assert first.policy_action_required is multi["policy_action_required"] is False
            assert first.settlement_state == multi["settlement_state"]
            assert first.delivery_status == multi["delivery_status"]
            assert first.value == multi["value"]
            if size == 65_537:
                assert first.settlement_state == "FAILED"
                assert first.error.code == multi["call_error"]["code"] == "MESSAGE_TOO_LARGE"
                assert first.delivery_status == "DELIVERED"
            else:
                assert first.settlement_state == "COMPLETED"
                assert first.error is multi["call_error"] is None
                if size == 64_000:
                    assert first.delivery_status == "DELIVERED"
                    assert first.value == "x" * (size - 2)
                else:
                    assert first.delivery_status == "MESSAGE_TOO_LARGE"
                    assert first.value is None
            await client.close(invocation)
            assert await client.call(handle, "context", {"effect_count": True}) == count
        await client.close(handle)
    assert "Task exception was never retrieved" not in capfd.readouterr().err


async def test_call_exception_retains_receipt_after_close():
    async with open_runtime() as host:
        client = host.observer
        handle = await client.open("/service")
        for size, state in ((65_300, "COMPLETED"), (65_537, "FAILED")):
            with pytest.raises(RemoteError) as caught:
                await client.call(handle, "effect", {"result_bytes": size})
            assert caught.value.code == "MESSAGE_TOO_LARGE"
            receipt = caught.value.receipt
            assert receipt.settlement_state == state
            assert receipt.dispatch_fact == "DISPATCHED"
            assert receipt.effect_evidence == "PROVIDER_REPORTED_EFFECT"
            with pytest.raises(RemoteError) as closed:
                await client.wait(receipt.invocation_id)
            assert closed.value.code == "INVALID_INVOCATION"
        assert await client.call(handle, "context", {"effect_count": True}) == 2
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="受管普通调用的首个预算后端为 Linux")
async def test_managed_negotiation_attenuation_and_generation_change(monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    async with open_runtime(rpc_payload=True) as host:
        client = host.observer
        opened = await client.open_receipt("/agent")
        assert "rpc_payload" not in opened
        handle = opened["handle_id"]
        data = {"rpc_payload_ref": "普通 JSON 字段"}

        async def probe():
            result = await client.call(handle, "outbound", {"data": data})
            assert result["downstream"]["payload"] == data
            return result

        result = await probe()
        generation = (await host.control.mapping_policy_status())["admission_generation"]
        assert result["hello"]["admission_generation"] == generation
        assert result["hello"]["mapped_directions"] == []
        for budget in result["budgets"]:
            assert budget["admission_generation"] == generation
            assert set(budget["actions"]) == {"context"}
            assert set(budget["actions"]["context"]) == {"request", "result"}
            assert all(0 < limit < 65536 for limit in budget["actions"]["context"].values())
        await host.control.configure_mapping("disable")
        assert (await probe())["budgets"] == [None, None]
        await host.control.configure_mapping("enable")
        assert (await host.control.mapping_policy_status())["admission_generation"] != generation
        assert (await probe())["budgets"] == [None, None]
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
@pytest.mark.parametrize("mode", ["threaded", "nonblocking"])
async def test_managed_mapped_results(monkeypatch, mode):
    monkeypatch.setenv("GHRAH_KERNEL_IPC", mode)
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    monkeypatch.setenv("GHRAH_MAPPING_WINDOW_BYTES", "16384")
    async with open_runtime(rpc_payload="results") as host:
        client = host.observer
        handle = await client.open("/agent")
        created = 0
        for i, size in enumerate((64000, 65300, 70003, 42)):
            result = await client.call(handle, "outbound", {"result_bytes": size})
            assert result["hello"]["mapped_directions"] == ["request", "result"]
            assert result["delivery"] == result["again"] == "DELIVERED", result
            assert result["same"] and result["stable"] and result["size"] == size
            assert result["count"] == 2 * i + 1
            assert result["state"] == "COMPLETED" and result["effect"] == "PROVIDER_REPORTED_EFFECT"
            created += size > 64000
            stats = await host.control.stats()
            assert stats["rpc_results_created"] == created
            assert (
                stats["rpc_results"]
                == stats["rpc_result_bytes"]
                == stats["mapping_reserved_bytes"]
                == 0
            )
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
@pytest.mark.parametrize(
    ("fault", "status"),
    [("ttl", "RESULT_EXPIRED"), ("revoke", "REVOKED"), ("quota", "MAPPING_QUOTA_EXCEEDED")],
)
async def test_frozen_result_failure_preserves_execution(monkeypatch, fault, status):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    options = {"result_bytes": 70003}
    if fault == "ttl":
        monkeypatch.setenv("GHRAH_RPC_RESULT_TTL_MS", "400")
        options["pause"] = 0.55
    if fault == "quota":
        monkeypatch.setenv("GHRAH_RPC_RESULT_BYTES", "70002")
    if fault == "revoke":
        options["revoke"] = True
    async with open_runtime(rpc_payload="results") as host:
        client = host.observer
        handle = await client.open("/agent")
        result = await client.call(handle, "outbound", options)
        assert result["count"] == 1 and result["state"] == "COMPLETED"
        assert result["delivery"] == (status if fault == "quota" else "DELIVERED")
        assert result["again"] == status and result["error"] is None
        assert result["effect"] == result["again_effect"] == "PROVIDER_REPORTED_EFFECT"
        stats = await host.control.stats()
        assert (
            stats["rpc_results"]
            == stats["rpc_result_bytes"]
            == stats["mapping_reserved_bytes"]
            == 0
        )
        assert (await client.call(handle, "outbound", {"result_bytes": 5}))[
            "delivery"
        ] == "DELIVERED"
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
async def test_close_stops_next_window_without_reusing_a_held_view(monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_MAPPING_WINDOW_BYTES", "16384")
    monkeypatch.setenv("GHRAH_MAPPING_OBJECTS", "1")
    async with open_runtime(rpc_payload="results") as host:
        client = host.observer
        handle = await client.open("/agent")
        live = await client.invoke(handle, "outbound", {"result_bytes": 70003, "hold": 0.3})
        async with asyncio.timeout(2):
            while True:
                stats = await host.control.stats()
                if (
                    stats["rpc_results_created"]
                    and stats["rpc_results"] == 0
                    and stats["mapping_receiver_held_bytes"]
                ):
                    break
                await asyncio.sleep(0.005)
        assert stats["mapping_reserved_bytes"] == 16384
        result = await client.wait(live)
        assert result.value == {"intact": True, "denied": "STALE_REFERENCE", "length": 16384}
        await client.close(live)
        assert (await host.control.stats())["mapping_reserved_bytes"] == 0
        assert (await client.call(handle, "outbound", {"result_bytes": 70003}))["stable"]
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
@pytest.mark.parametrize("mode", ["threaded", "nonblocking"])
async def test_alternate_request_and_result_representations(monkeypatch, mode):
    monkeypatch.setenv("GHRAH_KERNEL_IPC", mode)
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    monkeypatch.setenv("GHRAH_MAPPING_WINDOW_BYTES", "8192")
    monkeypatch.setenv("GHRAH_MAPPING_OBJECTS", "1")
    async with open_runtime(rpc_payload="results") as host:
        client = host.observer
        handle = await client.open("/agent")
        requests = results = 0
        for n, (size, response) in enumerate(
            ((10, 42), (10, 70003), (70001, 42), (70001, 70003), (10, 42)), 1
        ):
            value = await client.call(
                handle, "outbound", {"input_size": size, "result_bytes": response}
            )
            assert value["count"] == n and value["size"] == response
            requests += int(size > 65536)
            results += int(response > 65536)
            stats = await host.control.stats()
            assert stats["rpc_requests_created"] == requests
            assert stats["rpc_results_created"] == results
            assert (
                stats["rpc_requests"]
                == stats["rpc_results"]
                == stats["mapping_reserved_bytes"]
                == 0
            )
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
@pytest.mark.parametrize("fault", ["cancel", "revoke", "corrupt", "repeat", "quota"])
async def test_request_commit_and_execution_evidence(monkeypatch, fault):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_MAPPING_OBJECTS", "1")
    if fault == "quota":
        monkeypatch.setenv("GHRAH_RPC_RESULT_BYTES", "70002")
    async with open_runtime(rpc_payload="results") as host:
        client = host.observer
        handle = await client.open("/agent")
        result = await client.call(handle, "outbound", {"stage": fault})
        assert result["busy"] == "MAPPING_WINDOW_BUSY"
        assert result["blocked"] == "MAPPING_QUOTA_EXCEEDED"
        assert result["stale"] == result["forged"] == "STALE_REFERENCE"
        assert result["denied"] == "ACCESS_DENIED"
        assert not result["initial"] and result["committed"] == (fault not in ("cancel", "revoke"))
        assert result["count"] == int(fault in ("repeat", "quota"))
        if fault in ("cancel", "revoke"):
            assert result["dispatch"] == result["effect"] == "NOT_DISPATCHED"
            assert result["error"] == ("CANCELLED" if fault == "cancel" else "REVOKED")
        elif fault == "corrupt":
            assert result["dispatch"] == "DISPATCHED"
            assert result["effect"] == "PROVIDER_REPORTED_NO_EFFECT"
            assert result["error"] == "PROTOCOL_ERROR"
        else:
            assert result["dispatch"] == "DISPATCHED" and result["error"] is None
            assert result["effect"] == "PROVIDER_REPORTED_EFFECT"
            assert result["delivery"] == (
                "MAPPING_QUOTA_EXCEEDED" if fault == "quota" else "DELIVERED"
            )
        stats = await host.control.stats()
        assert stats["rpc_requests_created"] == 1
        async with asyncio.timeout(2):
            while stats["mapping_reserved_bytes"]:
                await asyncio.sleep(0.01)
                stats = await host.control.stats()
        assert (
            stats["rpc_requests"]
            == stats["mapping_reserved_bytes"]
            == stats["mapping_waiters"]
            == 0
        )
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
async def test_request_uses_negotiated_boundary(monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    async with open_runtime(rpc_payload="results") as host:
        client = host.observer
        handle = await client.open("/agent")
        for offset in (-1, 0, 1):
            result = await client.call(handle, "outbound", {"boundary": offset})
            assert result["length"] == result["budget"] + offset
            assert result["count"] == offset + 2
            assert (await host.control.stats())["rpc_requests_created"] == int(offset > 0)
        await client.close(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
async def test_disable_during_request_keeps_live_writer_charged(monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_MAPPING_OBJECTS", "1")
    async with open_runtime(rpc_payload="results") as host:
        client = host.observer
        handle = await client.open("/agent")
        key = await client.invoke(handle, "outbound", {"stage": "disable"})
        async with asyncio.timeout(2):
            while (await host.control.stats())["rpc_request_writers"] == 0:
                await asyncio.sleep(0.005)
        await host.control.configure_mapping("disable", drain_timeout_ms=0)
        stats = await host.control.stats()
        assert stats["rpc_requests"] == 0 and stats["mapping_reserved_bytes"] > 70000
        result = (await client.wait(key)).value
        assert result["dispatch"] == "NOT_DISPATCHED" and result["count"] == 0
        assert result["error"] == "MAPPING_DRAIN_TIMED_OUT"
        await client.close(key)
        async with asyncio.timeout(2):
            while (await host.control.stats())["mapping_reserved_bytes"]:
                await asyncio.sleep(0.01)
        await host.control.configure_mapping("enable")
        await client.close(handle)
