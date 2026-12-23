# SPDX-License-Identifier: Apache-2.0
"""以可控等待点检验登记提交、换代与候选回收的顺序。"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.provider import ProviderFault
from ghrah_observer_backend.adapters import targets
from ghrah_observer_backend.gateway import dispatch
from ghrah_observer_backend.server import application
from registry_fixture import Registry, publisher

ROUTE = {"method": "POST", "path": "/api/example", "action": "save"}
DESC = {"component": "app", "node": "main", "module": "ui.js", "routes": [ROUTE], "target": "/app"}
APP = publisher("app", "d")
REQUEST = DESC | {"generation": 1}


@pytest.fixture
async def registry(tmp_path):
    (tmp_path / "ui.js").touch()
    caller = AsyncMock()
    caller.open_receipt.return_value = {"domain_id": "d", "handle_id": "old"}
    reg = Registry(caller, {"app": tmp_path}, descriptions={"app": DESC})
    await reg.admit_managed("app", "d", 1)
    try:
        yield reg
    finally:
        reg.registrations.stop()
        await reg.targets.close()


async def test_tombstones_and_domain_cleanup(registry, caplog):
    assert await registry.withdraw_managed("app", "next", 3)
    assert not await registry.withdraw_managed("app", "next", 3)
    for generation in (1, 2, 3):
        with pytest.raises(ProviderFault) as error:
            await registry.admit_managed("app", "d", generation)
        assert error.value.code == "STALE_REFERENCE"
    await registry.admit_managed("app", "d", 4)
    assert not await registry.withdraw_managed("app", "other", 4)
    assert not await registry.withdraw_managed("app", "d", 3)
    with caplog.at_level(logging.INFO):
        assert not await registry.withdraw("d")
    assert "未携带代次" in caplog.text
    assert await registry.publish(APP, REQUEST | {"generation": 4})
    assert registry.catalog().revision == 1


async def test_legacy_cleanup_with_shared_domain(tmp_path):
    reg = Registry(None, dict.fromkeys(["app", "a", "b"], tmp_path), descriptions={"app": DESC})
    await reg.admit_managed("app", "d", 1)
    await reg.admit("a", "d")
    assert await reg.withdraw("d")
    assert set(reg.registrations.view.admissions) == {"app"}
    await reg.admit("a", "d")
    await reg.admit("b", "d")
    before = reg.registrations.view
    with pytest.raises(ProviderFault) as error:
        await reg.withdraw("d")
    assert error.value.code == "CONFLICT"
    assert reg.registrations.view is before


@pytest.mark.parametrize("change", ["withdraw", "replace", "cancel", "stop", "wrong_domain"])
async def test_open_racing_revocation_and_cancellation(registry, change):
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(*args, **kwargs):
        started.set()
        await release.wait()
        return {"handle_id": "unused", "domain_id": "other" if change == "wrong_domain" else "d"}

    caller = registry.caller
    caller.open_receipt.side_effect = delayed
    async with asyncio.timeout(3):
        task = asyncio.create_task(registry.publish(APP, REQUEST))
        await started.wait()
        if change == "withdraw":
            await registry.withdraw_managed("app", "d", 1)
        if change == "replace":
            await registry.admit_managed("app", "d", 2)
        if change == "stop":
            registry.registrations.stop()
        if change == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        release.set()
        if change != "cancel":
            with pytest.raises(ProviderFault) as error:
                await task
            assert error.value.code == (
                "PROVIDER_UNAVAILABLE" if change == "stop" else "ACCESS_DENIED"
            )
        await registry.targets.close()
    caller.close.assert_awaited_once_with("unused")
    assert registry.catalog().revision == 0 and not registry.publications


async def test_two_candidates_revoked_before_either_returns(registry):
    both = asyncio.Barrier(3)
    release = asyncio.Event()
    handles = iter(["first", "second"])

    async def open_target(*args, **kwargs):
        handle = next(handles)
        await both.wait()
        await release.wait()
        return {"domain_id": "d", "handle_id": handle}

    registry.caller.open_receipt.side_effect = open_target
    async with asyncio.timeout(3):
        tasks = [asyncio.create_task(registry.publish(APP, REQUEST)) for _ in range(2)]
        await both.wait()
        await registry.withdraw_managed("app", "d", 1)
        release.set()
        for task in tasks:
            with pytest.raises(ProviderFault):
                await task
    assert sorted(c.args[0] for c in registry.caller.close.await_args_list) == ["first", "second"]
    assert not registry.publications
    with pytest.raises(ProviderFault):
        await registry.publish(APP, REQUEST)
    assert registry.caller.open_receipt.await_count == 2


async def test_legacy_same_domain_readmitted_while_reading_assets(tmp_path):
    caller = AsyncMock()
    reg = Registry(caller, {"app": tmp_path})
    await reg.admit("app", "d")

    async def inspect(*args):
        await reg.withdraw("d")
        await reg.admit("app", "d")
        return "ui-test.js"

    reg.artifacts.inspect = inspect
    with pytest.raises(ProviderFault) as error:
        await reg.publish(APP, DESC)
    assert error.value.code == "ACCESS_DENIED"
    caller.open_receipt.assert_not_awaited()


async def test_open_budget_covers_waiting_for_sdk_slots(registry, monkeypatch):
    monkeypatch.setattr(targets, "RPC_SECONDS", 0.01)

    async def block(*args, **kwargs):
        await asyncio.Event().wait()

    registry.caller.open_receipt.side_effect = block
    with pytest.raises(ProviderFault) as error:
        await registry.publish(APP, REQUEST)
    assert error.value.code == "PROVIDER_UNAVAILABLE"
    assert not registry.publications
    registry.caller.close.assert_not_awaited()


async def test_slow_body_not_sent_to_same_domain_successor(registry):
    await registry.publish(APP, REQUEST)

    async def read():
        await registry.admit_managed("app", "d", 2)
        await registry.publish(APP, REQUEST | {"generation": 2})
        return b"{}"

    request = SimpleNamespace(
        method="POST",
        path=ROUTE["path"],
        headers={},
        content_type="application/json",
        clone=lambda **kwargs: SimpleNamespace(read=read),
    )
    response = await dispatch(registry, request)
    assert response.status == 404
    assert registry.catalog().revision == 3
    registry.caller.invoke.assert_not_awaited()


async def test_borrow_pins_original_and_old_cleanup_cannot_drop_new(registry):
    await registry.publish(APP, REQUEST)
    old = registry.visible("app")
    caller = registry.caller
    caller.invoke.return_value = "invocation"
    caller.wait.return_value = CallResult(
        "invocation", "COMPLETED", "DISPATCHED", "PROVIDER_REPORTED_EFFECT", {}, None
    )
    with registry.changes() as changed, registry.targets.borrow(old.publication_id) as original:
        task = asyncio.create_task(registry.admit_managed("app", "d", 2))
        await asyncio.wait_for(changed.wait(), 1)
        assert not task.done() and registry.route("POST", ROUTE["path"]) is None
        caller.open_receipt.return_value = {"domain_id": "d", "handle_id": "new"}
        await registry.publish(APP, REQUEST | {"generation": 2})
        current = registry.visible("app")
        assert (
            old.publication_id != current.publication_id
            and old.module_asset == current.module_asset
        )
        await original("save", {})
        caller.invoke.assert_awaited_once_with("old", "save", {}, timeout_ms=1500)
    assert await task
    assert registry.visible("app") is current
    assert [c.args[0] for c in caller.close.await_args_list] == ["invocation", "old"]
    registry.registrations.stop()
    await registry.targets.close()
    assert caller.close.await_args.args == ("new",)
    with pytest.raises(ProviderFault):
        await registry.admit_managed("app", "d", 3)


async def test_drain_timeout_and_close_failure_preserve_withdrawal(registry, caplog):
    await registry.publish(APP, REQUEST)
    token = registry.visible("app").publication_id
    registry.caller.close.side_effect = OSError("private")
    with registry.targets.borrow(token):
        assert await registry.withdraw_managed("app", "d", 1)
    assert token in caplog.text and "inflight=1" in caplog.text
    assert "关闭目标失败" in caplog.text and "private" not in caplog.text
    assert not registry.publications
    assert not await registry.withdraw_managed("app", "d", 1)
    registry.caller.close.assert_awaited_once_with("old")


async def test_visibility_and_conflicts_include_hidden_child(tmp_path):
    (tmp_path / "ui.js").touch()
    parent = {
        "component": "parent",
        "node": "parent",
        "slots": ["child"],
        "routes": [],
        "module": "ui.js",
    }
    caller = AsyncMock()
    caller.open_receipt.return_value = {"domain_id": "d", "handle_id": "child"}
    reg = Registry(
        caller,
        dict.fromkeys(["parent", "app", "rival"], tmp_path),
        {"app": {"parent": "parent", "slot": "child"}},
        {"app": DESC, "parent": parent},
    )
    await reg.admit_managed("app", "d", 1)
    await reg.admit("rival", "r")
    with reg.changes() as changed:
        await reg.publish(APP, REQUEST)
        assert not changed.is_set()
        child = reg.publications["app"]
        with pytest.raises(ProviderFault) as error:
            await reg.publish(
                publisher("rival", "r"), DESC | {"component": "rival", "node": "other"}
            )
        assert error.value.code == "CONFLICT"
        caller.open_receipt.assert_awaited_once()
        async with TestClient(TestServer(application(reg, tmp_path))) as client:
            for revision in range(4):
                if revision % 2:
                    await reg.admit_managed("parent", "p", revision)
                    await reg.publish(publisher("parent", "p"), parent | {"generation": revision})
                elif revision:
                    await reg.withdraw_managed("parent", "p", revision - 1)
                view = reg.registrations.view
                expected = bool(revision % 2)
                assert changed.is_set() == bool(revision)
                changed.clear()
                assert reg.catalog().revision == revision
                assert reg.publications["app"] is child
                assert bool(view.visible) == expected
                assert set(view.visible) == {node.component for node in view.catalog.nodes}
                assert view.routes == {
                    (route.method, route.path): (item, route)
                    for item in view.visible.values()
                    for route in item.routes
                }
                assert bool(reg.route("POST", ROUTE["path"])) == expected
                assert bool(view.catalog.desktop_directory()["nodes"]) == expected
                assert bool(reg.snapshot()["nodes"]) == expected
                async with client.get(f"/components/app/{child.module_asset}") as response:
                    assert response.status == (200 if expected else 404)
                assert reg.registrations.view is view
                with pytest.raises(TypeError):
                    view.publications["app"] = child
    reg.registrations.stop()
    await reg.targets.close()
    caller.close.assert_awaited_once_with("child")
