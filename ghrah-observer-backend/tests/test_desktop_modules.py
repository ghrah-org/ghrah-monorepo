# SPDX-License-Identifier: Apache-2.0
"""无服务的桌面模块必须独立登记并遵循应用许可。"""

import json
from hashlib import sha256

import pytest
from ghrah_observer_backend.desktop.applications import applications
from ghrah_observer_backend.desktop.modules import modules
from ghrah_observer_backend.desktop.protocol import encode
from ghrah_observer_backend.desktop.state import Desktop
from ghrah_observer_backend.registry import Registry


@pytest.fixture
def manifest(tmp_path):
    (tmp_path / "app.js").write_bytes(b"export default {}")
    data = {
        "schema": 1,
        "component": "note",
        "module": "app.js",
        "application": {
            "minimumHost": 1,
            "title": "笔记",
            "titleEn": "Notes",
            "required": ["textFiles"],
        },
    }
    (tmp_path / "application.json").write_text(json.dumps(data))
    return data


@pytest.mark.parametrize("grant", [True, False])
async def test_module_only_visible_to_compatible_desktop(tmp_path, manifest, grant):
    config = {"desktop_modules": {"note": str(tmp_path)}}
    assets = {}
    static = modules(config, assets)
    keys = frozenset(assets)
    empty = frozenset()
    rules = applications(
        config, keys, lenders=empty, hosts=empty, tabs=empty, files=keys if grant else empty
    )
    registry = Registry(None, assets, applications=rules, static_modules=static)
    assert registry.snapshot()["nodes"] == []
    assert not await registry.registrations.admit("note", "other", None)
    catalog = registry.catalog()
    (node,) = catalog.nodes
    assert sha256((tmp_path / "app.js").read_bytes()).hexdigest() in node.module
    desktop = encode(Desktop(catalog, applications=rules).snapshot())
    assert bool(desktop["directory"]["nodes"]) == grant
    assert desktop["applications"] == (
        [
            {
                "entry": node.publication,
                "title": "笔记",
                "titleEn": "Notes",
                "tabs": False,
                "files": True,
            }
        ]
        if grant
        else []
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"schema": True},
        {"component": "other"},
        {"module": "../app.js"},
        {"module": "missing.js"},
        {"routes": []},
        {"module": "link.js"},
    ],
)
def test_invalid_module_is_not_registered(tmp_path, manifest, patch):
    (tmp_path / "link.js").symlink_to(tmp_path / "app.js")
    (tmp_path / "application.json").write_text(json.dumps(manifest | patch))
    assets = {}
    with pytest.raises(ValueError):
        modules({"desktop_modules": {"note": str(tmp_path)}}, assets)
    assert not assets


def test_duplicate_or_relative_modules_fail_closed(tmp_path, manifest):
    config = {"desktop_modules": {"note": str(tmp_path)}}
    with pytest.raises(ValueError):
        modules(config, {"note": tmp_path})
    with pytest.raises(ValueError):
        modules(config | {"desktop_applications": {"note": {}}}, {})
    with pytest.raises(ValueError):
        modules({"desktop_modules": {"note": "."}}, {})
    assert not modules({}, {})
