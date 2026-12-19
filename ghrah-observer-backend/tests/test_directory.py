# SPDX-License-Identifier: Apache-2.0
"""普通页只在明确要求时交付发布身份，事件和快照共享投影。"""

import asyncio
import json
from pathlib import Path
from uuid import UUID

from aiohttp.test_utils import TestClient, TestServer
from ghrah_observer_backend.catalog import Catalog, Node, Parent
from ghrah_observer_backend.server import application
from registry_fixture import Registry, publisher


def test_page_and_desktop_share_published_nodes():
    contracts = Path(__file__).parents[2] / "contracts/observer"
    expected = json.loads((contracts / "directory-v2.json").read_text())
    desktop = json.loads((contracts / "desktop-v1.json").read_text())["directory"]
    catalog = Catalog(
        7,
        (
            Node("room", "room-domain", "room", "1" * 32, "/components/room/room.js", "main", None),
            Node(
                "composer",
                "composer-domain",
                "composer",
                "2" * 32,
                "/components/composer/composer.js",
                "composer",
                Parent("room", "room-domain"),
            ),
        ),
    )
    assert catalog.page("a" * 32) == expected
    assert catalog.directory(desktop=True) == desktop
    assert catalog.directory() == {
        "schema": 1,
        "nodes": [
            {k: v for k, v in node.items() if k not in ("publication", "component")}
            for node in expected["nodes"]
        ],
    }


async def _event(stream):
    async with asyncio.timeout(2):
        frame = await stream.content.readuntil(b"\n\n")
        assert frame.startswith(b"data: ")
        return json.loads(frame[6:])


async def test_http_and_events_select_the_same_snapshot(tmp_path):
    (tmp_path / "app.js").touch()
    registry = Registry(None, {"app": tmp_path})
    descriptor = {"component": "app", "module": "app.js", "node": "app", "routes": []}
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        for version in ("", "0", "3", "02", "2&schema=2", "1&schema=2"):
            for name in ("directory", "events"):
                async with client.get(f"/observer/{name}?schema={version}") as response:
                    assert response.status == 400
        async with (
            client.get("/observer/events?schema=2") as current,
            client.get("/observer/events") as legacy,
        ):
            empty = await _event(current)
            epoch = empty["epoch"]
            assert UUID(epoch).hex == epoch
            assert empty == {"schema": 2, "nodes": [], "revision": 0, "epoch": epoch}
            assert await _event(legacy) == {"schema": 1, "nodes": []}
            assert Registry(None, {}).snapshot(published=True)["epoch"] != epoch
            await registry.admit("app", "domain")
            await registry.publish(publisher("app", "domain"), descriptor)
            snapshot = await _event(current)
            old = await _event(legacy)
            assert snapshot["epoch"] == epoch and snapshot["revision"] == 1
            assert set(old["nodes"][0]) == {"id", "owner", "module", "slot"}
            for query, expected in [("", old), ("?schema=1", old), ("?schema=2", snapshot)]:
                async with client.get("/observer/directory" + query) as response:
                    assert response.headers["Cache-Control"] == "no-store"
                    assert await response.json() == expected
            assert await registry.withdraw("domain")
            assert await _event(current) == empty | {"revision": 2}
            assert await _event(legacy) == {"schema": 1, "nodes": []}


async def test_coalesced_same_domain_replacement_keeps_module_and_changes_publication(tmp_path):
    (tmp_path / "app.js").touch()
    descriptor = {"component": "app", "module": "app.js", "node": "app", "routes": []}
    registry = Registry(None, {"app": tmp_path}, descriptions={"app": descriptor})
    events = registry.snapshots(published=True)
    try:
        await registry.admit_managed("app", "d", 1)
        await registry.publish(publisher("app", "d"), descriptor | {"generation": 1})
        first = await anext(events)
        legacy = registry.snapshot()
        await registry.admit_managed("app", "d", 2)
        await registry.publish(publisher("app", "d"), descriptor | {"generation": 2})
        second = await anext(events)
        assert first["epoch"] == second["epoch"] and second["revision"] == first["revision"] + 2
        assert registry.snapshot() == legacy
        assert first["nodes"][0]["publication"] != second["nodes"][0]["publication"]
    finally:
        await events.aclose()
