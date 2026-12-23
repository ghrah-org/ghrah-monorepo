# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

from hashlib import sha256

import pytest
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.provider import ProviderFault
from ghrah_observer_backend.contributions import Contribution, contribution_entries
from ghrah_observer_backend.registry import Registry


class Caller:
    async def open_receipt(self, _path, *, actions):
        return {"domain_id": "domain:1", "handle_id": "handle:1"}

    async def close(self, _handle):
        pass


@pytest.fixture
def registration(tmp_path):
    (tmp_path / "dock.js").write_bytes(b"export const View = {};")
    registry = Registry(Caller(), {"first": tmp_path, "second": tmp_path, "third": tmp_path})
    registry.admit("first", "domain:1")
    context = ProviderContext(
        Subject("ghrah", "first", "service").ref,
        "session:1",
        "domain:1",
        "system",
        "scheme:1",
        "registry",
    )
    contribution = {
        "point": "instance.dock",
        "id": "evolution",
        "label": "自进化",
        "order": 20,
        "icon": "EvolutionIcon",
        "view": "EvolutionView",
    }
    payload = {
        "component": "first",
        "node": "first.contributions",
        "module": "dock.js",
        "routes": [],
        "contributions": [contribution],
    }
    return registry, context, payload


async def test_contribution_publication_is_not_rendered_as_a_node(registration, tmp_path):
    registry, context, payload = registration
    assert await registry.publish(context, payload)
    module = f"/components/first/dock-{sha256((tmp_path / 'dock.js').read_bytes()).hexdigest()}.js"
    assert registry.snapshot() == {
        "schema": 1,
        "nodes": [],
        "contributions": [
            {
                "point": "instance.dock",
                "id": "evolution",
                "label": "自进化",
                "order": 20,
                "icon": "EvolutionIcon",
                "view": "EvolutionView",
                "owner": "domain:1",
                "module": module,
            }
        ],
    }
    assert await registry.withdraw("domain:1")
    assert registry.snapshot() == {"schema": 1, "nodes": []}


async def test_contribution_order_is_stable_and_identity_is_global(registration, tmp_path):
    registry, context, payload = registration
    second = {**payload["contributions"][0], "id": "quality", "label": "质检", "order": 10}
    await registry.publish(
        context, {**payload, "contributions": [payload["contributions"][0], second]}
    )
    assert [item["id"] for item in registry.snapshot()["contributions"]] == ["quality", "evolution"]

    registry.admit("second", "domain:2")
    original = tmp_path / "other.js"
    original.write_bytes(b"export const View = {};")
    other_context = ProviderContext(
        Subject("ghrah", "second", "service").ref,
        "session:2",
        "domain:2",
        "system",
        "scheme:2",
        "registry",
    )
    other_payload = {
        **payload,
        "component": "second",
        "node": "second.contributions",
        "module": "other.js",
        "contributions": [
            {**payload["contributions"][0], "id": "review", "label": "评审", "order": 5}
        ],
    }
    assert await registry.publish(other_context, other_payload)
    assert [(item["id"], item["owner"]) for item in registry.snapshot()["contributions"]] == [
        ("review", "domain:2"),
        ("quality", "domain:1"),
        ("evolution", "domain:1"),
    ]

    registry.admit("third", "domain:3")
    rival_context = ProviderContext(
        Subject("ghrah", "third", "service").ref,
        "session:3",
        "domain:3",
        "system",
        "scheme:3",
        "registry",
    )
    rival_payload = {
        **payload,
        "component": "third",
        "node": "third.contributions",
        "routes": [],
        "contributions": [{**payload["contributions"][0], "order": 1}],
    }
    with pytest.raises(ProviderFault, match="扩展贡献已登记"):
        await registry.publish(rival_context, rival_payload)
    assert [item["owner"] for item in registry.snapshot()["contributions"]] == [
        "domain:2",
        "domain:1",
        "domain:1",
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("point", "InstanceDock"),
        ("point", "dock"),
        ("id", "_private"),
        ("id", "Upper"),
        ("label", "  "),
        ("order", True),
        ("order", 10001),
        ("icon", "not-a-export"),
        ("view", ""),
        ("slot", "main"),
    ],
)
async def test_invalid_contribution_descriptions_have_no_effect(registration, field, value):
    registry, context, payload = registration
    contribution = {**payload["contributions"][0], field: value}
    with pytest.raises(ProviderFault) as error:
        await registry.publish(context, {**payload, "contributions": [contribution]})
    assert error.value.code == "INVALID_ARGUMENT"
    assert registry.snapshot() == {"schema": 1, "nodes": []}


async def test_duplicate_or_malformed_collection_is_rejected(registration):
    registry, context, payload = registration
    with pytest.raises(ProviderFault, match="扩展贡献"):
        await registry.publish(context, {**payload, "contributions": {}})
    with pytest.raises(ProviderFault, match="扩展贡献"):
        await registry.publish(
            context, {**payload, "contributions": [payload["contributions"][0]] * 2}
        )
    assert registry.snapshot() == {"schema": 1, "nodes": []}


async def test_contribution_cannot_also_claim_a_placement(registration, tmp_path):
    registry, context, payload = registration
    registry.admit("second", "domain:1")
    registry.placements = Registry(
        registry.caller,
        registry.assets,
        {"first": {"parent": "second", "slot": "body"}},
    ).placements
    parent = {
        "component": "second",
        "node": "second.root",
        "module": "dock.js",
        "routes": [],
        "slots": ["body"],
    }
    parent_context = ProviderContext(
        Subject("ghrah", "second", "service").ref,
        "session:1",
        "domain:1",
        "system",
        "scheme:1",
        "registry",
    )
    assert await registry.publish(parent_context, parent)
    with pytest.raises(ProviderFault, match="扩展贡献"):
        await registry.publish(context, payload)
    assert [node["id"] for node in registry.snapshot()["nodes"]] == ["second.root"]


def test_contribution_entries_default_metadata_does_not_leak_into_wire_shape():
    item = Contribution("instance.dock", "quality", "质检", 100, "Icon", "View")
    assert contribution_entries((item,), owner="domain:1", module="/module.js") == [
        {
            "point": "instance.dock",
            "id": "quality",
            "label": "质检",
            "order": 100,
            "icon": "Icon",
            "view": "View",
            "owner": "domain:1",
            "module": "/module.js",
        }
    ]
