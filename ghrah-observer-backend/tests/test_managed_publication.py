# SPDX-License-Identifier: Apache-2.0
"""正式 Observer 登记的父链显示、幂等和撤销代次。"""

from types import SimpleNamespace

import pytest
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.provider import ProviderFault
from ghrah_observer_backend.registry import Registry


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
