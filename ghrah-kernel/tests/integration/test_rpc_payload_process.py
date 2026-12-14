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
