# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
from dataclasses import replace
from hashlib import sha256
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.provider import ProviderFault
from ghrah_kernel.rpc_requests import request_capacity
from ghrah_observer_backend.registration import MAX_REQUEST_BODY_BYTES, parse_route
from ghrah_observer_backend.server import application
from registry_fixture import Registry


class Caller:
    def __init__(self):
        self.closed = []
        self.domain = "domain:1"

    async def open_receipt(self, _path, *, actions):
        assert actions == ["read"]
        return {"domain_id": self.domain, "handle_id": f"handle:{self.domain}"}

    async def close(self, handle):
        self.closed.append(handle)


@pytest.fixture
async def setup(tmp_path):
    (tmp_path / "counter.js").touch()
    caller = Caller()
    registry = Registry(caller, {"first": tmp_path, "second": tmp_path})
    await registry.admit("first", "domain:1")
    context = ProviderContext(
        Subject("ghrah", "first", "service").ref,
        "session:1",
        "domain:1",
        "system",
        "scheme:1",
        "registry",
    )
    payload = {
        "component": "first",
        "target": "/counter",
        "node": "counter.main",
        "module": "counter.js",
        "routes": [{"method": "GET", "path": "/api/counter", "action": "read"}],
    }
    return caller, registry, context, payload


async def test_conflict_leaves_previous_routes_and_directory_unchanged(setup):
    caller, registry, context, payload = setup
    await registry.publish(context, payload)
    before = registry.snapshot()
    caller.domain = "domain:2"
    rival = replace(
        context, caller_domain_id=caller.domain, principal=Subject("ghrah", "second", "service").ref
    )
    await registry.admit("second", caller.domain)
    with pytest.raises(ProviderFault, match="已登记"):
        await registry.publish(rival, {**payload, "component": "second", "node": "other"})
    assert registry.snapshot() == before
    assert registry.route("GET", "/api/counter")[0].domain_id == context.caller_domain_id
    assert caller.closed == []


async def test_registration_and_withdraw_check_instance_ownership(setup):
    caller, registry, context, payload = setup
    caller.domain = "domain:2"
    with pytest.raises(ProviderFault, match="本实例"):
        await registry.publish(context, payload)
    assert registry.snapshot()["nodes"] == []
    assert await registry.withdraw("domain:1")
    await registry.admit("first", caller.domain)
    await registry.publish(replace(context, caller_domain_id=caller.domain), payload)
    assert not await registry.withdraw("domain:1")
    assert registry.snapshot()["nodes"][0]["owner"] == "domain:2"
    assert await registry.withdraw("domain:2")
    assert registry.snapshot()["nodes"] == []


async def test_module_urls_change_with_content_at_the_same_node(setup, tmp_path):
    _, registry, context, payload = setup
    asset = tmp_path / "counter.js"
    shell = b"<html></html>"
    (tmp_path / "index.html").write_bytes(shell)
    (tmp_path / "app.js").write_bytes(b"export {};")
    previous = None
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        for path in ("/", "/shell/app.js"):
            response = await client.get(path)
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-cache"
            await response.read()
        for content in (b"export default 1;", b"export default 2;"):
            asset.write_bytes(content)
            await registry.admit("first", context.caller_domain_id)
            assert await registry.publish(context, payload)
            directory = await client.get("/observer/directory")
            node = (await directory.json())["nodes"][0]
            url = f"/components/first/counter-{sha256(content).hexdigest()}.js"
            assert node["module"] == url
            assert node["owner"] == context.caller_domain_id
            assert node["id"] == payload["node"]
            response = await client.get(url)
            assert response.headers["Cache-Control"] == "no-cache"
            assert response.status == 200
            assert await response.read() == content
            if previous is not None:
                async with client.get(previous) as stale:
                    assert stale.status == 404
            previous = url
            assert await registry.withdraw(context.caller_domain_id)


async def test_delivered_value_survives_cleanup_failure(setup, tmp_path) -> None:
    """清理观察引用失联时，HTTP 仍返回原值并归还发布的在途计数。"""
    caller, registry, context, payload = setup
    await registry.publish(context, payload)
    caller.invoke = AsyncMock(return_value="one")
    caller.wait = AsyncMock(
        return_value=CallResult(
            "one", "COMPLETED", "DISPATCHED", "PROVIDER_REPORTED_EFFECT", {"count": 1}, None
        )
    )
    caller.close = AsyncMock(side_effect=OSError())
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        async with client.get("/api/counter") as response:
            assert response.status == 200
            assert await response.json() == {"count": 1}
    assert registry.targets.inflight(registry.visible("first").publication_id) == 0
    caller.invoke.assert_awaited_once()
    caller.close.assert_awaited_once_with("one")


async def test_withdraw_fences_registration_waiting_for_open(setup, monkeypatch):
    caller, registry, context, payload = setup
    original = caller.open_receipt
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(*args, **kwargs):
        started.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(caller, "open_receipt", delayed)
    registering = asyncio.create_task(registry.publish(context, payload))
    await started.wait()
    assert await registry.withdraw("domain:1")
    release.set()
    with pytest.raises(ProviderFault, match="本实例"):
        await registering
    assert registry.snapshot()["nodes"] == []
    assert caller.closed == ["handle:domain:1"]


async def test_nested_child_is_hidden_with_parent_and_reparented_on_republish(setup):
    caller, flat, parent, payload = setup
    registry = Registry(caller, flat.assets, {"second": {"parent": "first", "slot": "composer"}})
    await registry.admit("first", "domain:1")
    child = replace(
        parent, caller_domain_id="domain:2", principal=Subject("ghrah", "second", "service").ref
    )
    child_payload = {
        **payload,
        "component": "second",
        "node": "child.node",
        "routes": [{"method": "GET", "path": "/api/child", "action": "read"}],
    }
    await registry.admit("second", "domain:2")
    caller.domain = "domain:2"
    with pytest.raises(ProviderFault, match="父构件或插槽"):
        await registry.publish(child, child_payload)
    caller.domain = "domain:1"
    await registry.publish(parent, {**payload, "slots": ["composer"]})
    caller.domain = "domain:2"
    await registry.publish(child, child_payload)
    child_node = next(node for node in registry.snapshot()["nodes"] if node["id"] == "child.node")
    assert child_node["slot"] == "composer"
    assert child_node["parent"] == {"id": "counter.main", "owner": "domain:1"}
    assert registry.route("GET", "/api/child")

    assert await registry.withdraw("domain:1")
    assert not registry.snapshot()["nodes"]
    assert registry.route("GET", "/api/child") is None
    assert registry.visible("second") is None
    assert "second" in registry.publications

    caller.domain = "domain:3"
    await registry.admit("first", caller.domain)
    await registry.publish(
        replace(parent, caller_domain_id=caller.domain), {**payload, "slots": ["composer"]}
    )
    current = next(node for node in registry.snapshot()["nodes"] if node["id"] == "child.node")
    assert current["owner"] == "domain:2"
    assert current["parent"]["owner"] == "domain:3"
    assert registry.route("GET", "/api/child")
    assert await registry.withdraw("domain:2")
    assert [node["owner"] for node in registry.snapshot()["nodes"]] == ["domain:3"]


async def test_reject_cyclic_node_placements(setup):
    caller, registry, _, _ = setup
    with pytest.raises(ValueError, match="父子关系成环"):
        Registry(
            caller,
            registry.assets,
            {
                "first": {"parent": "second", "slot": "body"},
                "second": {"parent": "first", "slot": "body"},
            },
        )


async def test_catalog_is_immutable_and_subscription_ends_with_scope(setup):
    _, registry, context, payload = setup
    empty = registry.catalog()
    with registry.changes() as changed:
        await registry.publish(context, payload)
        assert changed.is_set()
        changed.clear()
        first = registry.catalog()
        assert first.revision == empty.revision + 1
        assert not empty.nodes
        snapshot = registry.snapshot()
        assert first.page(snapshot["epoch"]) == snapshot
        assert first.nodes[0].component == "first"
        snapshot["nodes"].clear()
        assert registry.snapshot()["nodes"]
        assert registry.catalog() == first
    await registry.withdraw("domain:1")
    assert not changed.is_set()
    assert first.nodes and not registry.catalog().nodes


def test_rpc_capacity_is_explicit_and_only_for_ordinary_posts():
    route = {"method": "POST", "path": "/api/example/save", "action": "save"}
    mapped = route | {"request_body_bytes": "rpc"}
    assert parse_route(mapped).request_body_bytes == request_capacity()
    for invalid in (
        route | {"request_body_bytes": MAX_REQUEST_BODY_BYTES + 1},
        mapped | {"method": "GET"},
        mapped
        | {"upload": {"append": "append", "finish": "finish", "abort": "abort", "max_bytes": 1024}},
    ):
        with pytest.raises(ProviderFault) as error:
            parse_route(invalid)
        assert error.value.code == "INVALID_ARGUMENT"


async def test_managed_rpc_post_keeps_approved_descriptor_and_fixed_limits(setup, tmp_path):
    caller, _, context, payload = setup
    route = payload["routes"][0] | {"method": "POST"}
    payload["routes"] = [route]
    settings = {"first": ["read"]}
    registry = Registry(
        caller, {"first": tmp_path}, descriptions={"first": payload}, rpc_request_actions=settings
    )
    await registry.admit_managed("first", "domain:1", 1)
    request = payload | {"generation": 1}
    with pytest.raises(ProviderFault, match="核定输入不符"):
        await registry.publish(
            context, request | {"routes": [route | {"request_body_bytes": "rpc"}]}
        )
    await registry.publish(context, request)
    assert registry.route("POST", "/api/counter")[1].request_body_bytes == request_capacity()
    assert "request_body_bytes" not in route
    for invalid in (
        {"method": "GET"},
        {"request_body_bytes": 128},
        {"upload": {}},
        {"action": "other"},
    ):
        descriptor = payload | {"routes": [route | invalid]}
        with pytest.raises(ValueError, match="RPC 请求额度"):
            Registry(
                caller,
                {"first": tmp_path},
                descriptions={"first": descriptor},
                rpc_request_actions=settings,
            )
