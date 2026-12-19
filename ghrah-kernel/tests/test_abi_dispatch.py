# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0


"""基础入口走真实服务链。扩展另验协商和权限，不计入基础入口。"""

import asyncio

import pytest
from _mechanism.bootstrap import open_service_chain
from test_events_streams import stream_command
from test_process_snapshot import connected, view_id
from test_references import denied
from test_service_chain import assert_clean

from ghrah_kernel.abi import ABI_ENTRIES
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.process_reconciliation import EXIT_ACK
from ghrah_kernel.snapshot_contract import SNAPSHOT_PAGES

ENTRIES = (
    "hello",
    "register",
    "open",
    "dup",
    "invoke",
    "wait",
    "cancel",
    "close",
    "revoke",
    "subscribe",
    "channel",
    "shutdown",
    "read",
    "write",
)


async def exercise_entries():
    # 服务链启动时经 hello 与 register 装配，退出时经 shutdown 确认回收。
    async with open_service_chain() as host:
        client = host.observer
        assert client.session["session_id"] and host.services["tools"]["scheme_handles"]
        root = await client.open("/scheme/ability/main")
        child = (await client.dup(root, actions=["echo"]))["handle_id"]
        # Provider 自有正文可包含与内置参数同名的任意业务值。
        body = {"milliseconds": False, "domain": [], "unknown": {"spawn_key": None}}
        ref = await client.invoke(child, "echo", body)
        result = await client.wait(ref)
        assert result.settlement_state == "COMPLETED" and result.delivery_status == "DELIVERED"
        assert result.value == body
        assert await client.cancel(ref) == {"accepted": False, "terminal": True}
        assert (await client.close(ref))["closed"]
        await client.revoke({"type": "handle", "handle": child})
        await denied(client.invoke(child, "echo", body), "REVOKED")
        subscription = await client.subscribe(root)
        assert (await client.wait_item(subscription))["value"] == {"ready": True}
        upload = await client.channel(root, direction="upload")
        assert await client.write(upload["handle_id"], b"request") == 7
        download = await client.channel(root, direction="download")
        await stream_command(host, download, "write", hex=b"reply".hex())
        assert (await client.read(download["handle_id"])).data == b"reply"
        for handle in (upload["handle_id"], download["handle_id"], subscription, child, root):
            await client.close(handle)
    assert_clean(host)
    return host.final_report["abi_calls"]


@pytest.fixture(scope="module")
def dispatch_counts():
    return asyncio.run(exercise_entries())


@pytest.mark.parametrize("entry", ENTRIES)
def test_each_basic_entry_reaches_kernel(entry, dispatch_counts):
    assert ABI_ENTRIES == ENTRIES
    assert dispatch_counts[entry]["accepted"] >= 1


async def test_mapping_extension_requires_negotiation_and_admin_rights(monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    kernel = Kernel()
    try:
        async with connected(kernel) as admin, connected(kernel, role="observer") as guest:
            assert "shared_mapping" not in admin.session
            await denied(admin._request("map"), "NOT_SUPPORTED")
            await denied(admin.query_mapping("missing"), "NOT_SUPPORTED")
            assert admin.session["mapping_policy_version"] == 1
            assert (await admin.mapping_policy_status())["reserved_bytes"] == 0
            await denied(guest.mapping_policy_status(), "ACCESS_DENIED")
            assert not {"map", "shared_mapping"} & set(ABI_ENTRIES)
    finally:
        await kernel.aclose()
        assert not kernel.errors


@pytest.mark.parametrize("paging,ack", [(False, False), (False, True), (True, False), (True, True)])
async def test_process_extensions_are_independent_and_bootstrap_only(paging, ack):
    kernel = Kernel()
    try:
        async with connected(kernel, paging=paging, exit_ack=ack) as admin:
            assert (admin.session.get(SNAPSHOT_PAGES) is True) is paging
            assert (admin.session.get(EXIT_ACK) is True) is ack
            proc = admin.session["proc_handle"]
            view = view_id(admin)
            request = admin.call(proc, "snapshot", {"view": view, "offset": 0})
            if paging:
                assert (await request)["done"]
                await admin.call(proc, "snapshot", {"release": view})
            else:
                await denied(request, "NOT_SUPPORTED")
            await denied(
                admin.call(proc, "ack_exit", {}), "INVALID_ARGUMENT" if ack else "ACCESS_DENIED"
            )
        async with connected(kernel, role="observer", paging=paging, exit_ack=ack) as guest:
            assert not {SNAPSHOT_PAGES, EXIT_ACK, "proc_handle"} & guest.session.keys()
    finally:
        await kernel.aclose()
        assert not kernel.errors
