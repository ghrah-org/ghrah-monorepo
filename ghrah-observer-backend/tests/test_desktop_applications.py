# SPDX-License-Identifier: Apache-2.0
"""应用只有在许可与实际登记同时存在时才对桌面可见。"""

import pytest
from ghrah_observer_backend.catalog import Catalog, Node, Parent
from ghrah_observer_backend.desktop.applications import applications
from ghrah_observer_backend.desktop.protocol import encode
from ghrah_observer_backend.desktop.state import Action, Command, Desktop, Rejection

ROOT = Node("demo", "one", "demo", "1" * 32, "/components/demo/app.js", "main", None)
CHILD = Node(
    "child", "two", "child", "2" * 32, "/components/child/view.js", "slot", Parent("demo", "one")
)
BASE = {"title": "示例", "minimumHost": 1}
KEYS = frozenset({"demo"})


def _rules(config, **permissions):
    empty = dict.fromkeys(("tabs", "lenders", "hosts", "files"), frozenset())
    return applications(config, KEYS, **(empty | permissions))


def _desktop(spec, **permissions):
    rules = _rules({"desktop_applications": {"demo": spec}}, **permissions)
    return Desktop(Catalog(1, (CHILD, ROOT)), applications=rules)


def test_empty_and_legacy_configuration():
    assert not _rules({}).declared
    empty = Desktop(Catalog(1, ()), applications=_rules({"desktop_applications": {}}))
    assert encode(empty.snapshot())["applications"] == []
    assert empty.execute(Command(1, 0, Action.LAUNCH, "@editor")) == Rejection.STALE_TARGET
    assert not applications(
        {}, frozenset({"text-editor"}), tabs=KEYS, lenders=KEYS, hosts=KEYS, files=KEYS
    ).declared


@pytest.mark.parametrize(
    "spec",
    [
        BASE | {"minimumHost": 2},
        BASE | {"required": ["unknown"]},
        BASE | {"required": ["textFiles"]},
        BASE | {"required": ["quote"]},
        BASE | {"required": ["offer"]},
    ],
)
def test_missing_requirement_hides_subtree_and_denies_launch(spec):
    desktop = _desktop(spec, hosts=KEYS, lenders=KEYS)
    initial = desktop.snapshot()
    assert initial.catalog.nodes == ()
    assert not initial.applications
    assert desktop.execute(Command(1, 0, Action.LAUNCH, ROOT.publication)) == Rejection.STALE_TARGET
    assert desktop.snapshot() is initial


def test_optional_grants_do_not_imply_each_other():
    spec = BASE | {"required": ["tabs"], "optional": ["future", "quote", "textFiles"]}
    desktop = _desktop(spec, tabs=KEYS, lenders=KEYS, hosts=KEYS)
    payload = encode(desktop.snapshot())
    assert payload["applications"] == [
        {"entry": ROOT.publication, "title": "示例", "tabs": True, "files": False}
    ]
    assert payload["hosts"] == [ROOT.publication]
    assert not payload["lenders"]
    assert not desktop.snapshot().allowed
    files = _desktop(BASE | {"required": ["textFiles"]}, files=KEYS, tabs=KEYS)
    assert files.snapshot().applications[0].capabilities == {"textFiles"}
    assert not files.snapshot().lenders and not files.snapshot().hosts


@pytest.mark.parametrize(
    "patch",
    [
        {"minimumHost": True},
        {"minimumHost": 0},
        {"title": " "},
        {"entry": "@editor"},
        {"optional": ["tabs", "tabs"]},
        {"required": "tabs"},
        {"required": [None]},
        {"required": ["offer"], "optional": ["offer"]},
    ],
)
def test_malformed_declaration_rejected(patch):
    with pytest.raises(ValueError):
        _desktop(BASE | patch)
