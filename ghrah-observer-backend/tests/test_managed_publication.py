# SPDX-License-Identifier: Apache-2.0
"""正式 Observer 登记的父链显示、幂等和撤销代次。"""

from types import SimpleNamespace

import pytest
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.provider import ProviderFault
from registry_fixture import Registry


def _context(component, domain):
    return SimpleNamespace(
        principal=Subject("ghrah", component, "service").ref, caller_domain_id=domain
    )


async def test_child_visibility_and_late_registration(tmp_path):
    (tmp_path / "node.js").touch()
    descriptions = {
        key: {"component": key, "node": key, "module": "node.js", "routes": [], "slots": slots}
        for key, slots in (("parent", ["child"]), ("child", []))
    }
    registry = Registry(
        None,
        dict.fromkeys(descriptions, tmp_path),
        {"child": {"parent": "parent", "slot": "child"}},
        descriptions,
    )
    request = descriptions["child"] | {"generation": 1}
    await registry.admit_managed("child", "old-child", 1)
    assert await registry.publish(_context("child", "old-child"), request)
    assert not await registry.publish(_context("child", "old-child"), request)
    assert registry.visible("child") is None
    await registry.admit_managed("parent", "parent-domain", 2)
    await registry.publish(
        _context("parent", "parent-domain"), descriptions["parent"] | {"generation": 2}
    )
    assert registry.visible("child").domain_id == "old-child"
    assert await registry.withdraw_managed("child", "old-child", 1)
    with pytest.raises(ProviderFault):
        await registry.admit_managed("child", "old-child", 1)
    with pytest.raises(ProviderFault):
        await registry.publish(_context("child", "old-child"), request)
    assert await registry.admit_managed("child", "new-child", 3)
    assert not await registry.withdraw_managed("child", "old-child", 1)
    with pytest.raises(ProviderFault):
        await registry.publish(
            _context("child", "new-child"), request | {"generation": 3, "node": "changed"}
        )
    assert await registry.publish(_context("child", "new-child"), request | {"generation": 3})
    assert registry.visible("child").domain_id == "new-child"


async def test_domain_cleanup_cannot_remove_managed_publication(tmp_path):
    (tmp_path / "ui.js").touch()
    descriptor = {"component": "app", "node": "app", "module": "ui.js", "routes": []}
    registry = Registry(None, {"app": tmp_path}, descriptions={"app": descriptor})
    await registry.admit_managed("app", "domain", 1)
    request = descriptor | {"generation": 1}
    await registry.publish(_context("app", "domain"), request)
    before = registry.catalog()
    assert not await registry.withdraw("domain")
    assert registry.catalog() == before
    assert not await registry.publish(_context("app", "domain"), request)
    with pytest.raises(ProviderFault) as exc:
        await registry.admit("app", "domain")
    assert exc.value.code == "INVALID_ARGUMENT"


async def test_same_generation_race_closes_only_losing_candidate(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    (tmp_path / "ui.js").touch()
    descriptor = {
        "component": "app",
        "node": "app",
        "module": "ui.js",
        "target": "/target",
        "routes": [{"method": "GET", "path": "/api/test", "action": "read"}],
    }
    caller = AsyncMock()
    both = asyncio.Barrier(2)
    opened = []

    async def prepare(*args, **kwargs):
        name = str(len(opened))
        opened.append(name)
        await both.wait()
        return {"domain_id": "domain", "handle_id": name}

    caller.open_receipt.side_effect = prepare
    registry = Registry(caller, {"app": tmp_path}, descriptions={"app": descriptor})
    await registry.admit_managed("app", "domain", 1)

    async def publish():
        return await registry.publish(_context("app", "domain"), descriptor | {"generation": 1})

    results = await asyncio.wait_for(asyncio.gather(publish(), publish()), timeout=2)
    assert sorted(results) == [False, True]
    assert registry.catalog().revision == 1
    assert not await publish()
    assert caller.open_receipt.await_count == 2
    caller.close.assert_awaited_once()
    assert await registry.withdraw_managed("app", "domain", 1)
    assert sorted(c.args[0] for c in caller.close.await_args_list) == ["0", "1"]
