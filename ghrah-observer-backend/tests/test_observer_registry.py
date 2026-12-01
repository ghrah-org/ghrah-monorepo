# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
from dataclasses import replace

import pytest
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.provider import ProviderFault
from ghrah_observer_backend.registry import Registry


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
def setup(tmp_path):
    (tmp_path / "counter.js").touch()
    caller = Caller()
    registry = Registry(caller, {"first": tmp_path, "second": tmp_path})
    registry.admit("first", "domain:1")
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
    registry.admit("second", caller.domain)
    with pytest.raises(ProviderFault, match="已登记"):
        await registry.publish(rival, {**payload, "component": "second", "node": "other"})
    assert registry.snapshot() == before
    assert registry.route("GET", "/api/counter")[0].domain_id == context.caller_domain_id
    assert caller.closed == ["handle:domain:2"]


async def test_registration_and_withdraw_check_instance_ownership(setup):
    caller, registry, context, payload = setup
    caller.domain = "domain:2"
    with pytest.raises(ProviderFault, match="本实例"):
        await registry.publish(context, payload)
    assert registry.snapshot()["nodes"] == []
    assert await registry.withdraw("domain:1")
    registry.admit("first", caller.domain)
    await registry.publish(replace(context, caller_domain_id=caller.domain), payload)
    assert not await registry.withdraw("domain:1")
    assert registry.snapshot()["nodes"][0]["owner"] == "domain:2"
    assert await registry.withdraw("domain:2")
    assert registry.snapshot()["nodes"] == []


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
