# SPDX-License-Identifier: Apache-2.0
"""多窗协议的双端样例、拒绝边界与连接隔离。"""

import json
from pathlib import Path
from uuid import UUID

import pytest
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer
from ghrah_observer_backend.catalog import Catalog, Node, Parent
from ghrah_observer_backend.desktop.applications import Application, Applications
from ghrah_observer_backend.desktop.protocol import DECODERS, MissingRequestError, dispatch, encode
from ghrah_observer_backend.desktop.state import Desktop
from ghrah_observer_backend.desktop.topology import Topology
from ghrah_observer_backend.desktop.tree import Location
from ghrah_observer_backend.registry import Registry
from ghrah_observer_backend.server import application

EDITOR = Node("note", "local", "note", "e" * 32, "/components/note/app.js", "main", None)
APPS = Applications((Application("note", "文本编辑器", frozenset({"tabs", "quote", "textFiles"})),))
CONTRACTS = Path(__file__).parents[2] / "contracts/observer"
SAMPLE = json.loads((CONTRACTS / "desktop-split.json").read_text())
INVALID = json.loads((CONTRACTS / "desktop-invalid-slots.json").read_text())
ENTRY = SAMPLE["apps"][0]["entry"]


def _command(snapshot, action, target, **kwargs):
    return {
        "request": snapshot["revision"] + 1,
        "desktop": snapshot["desktop"],
        "catalog": snapshot["catalog"],
        "revision": snapshot["revision"],
        "action": action,
        "target": target,
        **kwargs,
    }


def _apply(desktop, action, target, **kwargs):
    before = encode(desktop.snapshot())
    command = _command(before, action, target, **kwargs)
    receipt = dispatch(desktop, json.dumps(command))
    assert receipt.error is None and receipt.request == command["request"]
    return encode(desktop.snapshot(), receipt)


@pytest.fixture
def split(monkeypatch):
    ids = iter(UUID(str(i) * 32) for i in (0, 3, 4, 5, 6, 7))
    for module in ("state", "changes"):
        monkeypatch.setattr(f"ghrah_observer_backend.desktop.{module}.uuid4", lambda: next(ids))
    root = Node("room", "room-domain", "room", ENTRY, "/components/room/room.js", "main", None)
    child = Node(
        "composer",
        "composer-domain",
        "composer",
        "2" * 32,
        "/components/composer/composer.js",
        "composer",
        Parent("room", "room-domain"),
    )
    desktop = Desktop(Catalog(2, (root, child)), tabbed=frozenset({"room"}))
    first = _apply(desktop, "launch", ENTRY)
    window = first["surfaces"][0]["id"]
    second = _apply(desktop, "newTab", window)
    tab = second["surfaces"][-1]["id"]
    actual = _apply(desktop, "split", tab, source={"parent": window, "slot": "tabs"})
    assert actual == SAMPLE
    return desktop


@pytest.mark.parametrize("invalid", INVALID)
def test_reject_invalid_shared_slot_samples(split, invalid):
    tree = split.snapshot().topology
    slots = {
        key: items
        for key, items in tree.attachment.slots.items()
        if key.parent != invalid["parent"]
    }
    slots[Location(invalid["parent"], invalid["slot"])] = tuple(invalid["children"])
    with pytest.raises(ValueError):
        Topology(tree.root, tree.instances, tree.surfaces, slots)


def test_move_ends_single_window_and_rejects_late_commands(split):
    window, first, tab, single = [s["id"] for s in SAMPLE["surfaces"]]
    source = {"parent": single, "slot": "content"}
    destination = {"parent": window, "slot": "tabs"}
    merged = _apply(split, "move", tab, source=source, destination=destination, before=first)
    assert merged["slots"][0]["children"] == [window]
    assert merged["slots"][1]["children"] == [tab, first]
    assert merged["revision"] == 4 and merged["surfaces"] == SAMPLE["surfaces"][:-1]
    before = split.snapshot()
    for snapshot, error in [(SAMPLE, "STALE_REVISION"), (merged, "STALE_TARGET")]:
        result = dispatch(split, json.dumps(_command(snapshot, "close", single)))
        assert result.error == error
        assert split.snapshot() is before


def test_reject_wrong_desktop_or_malformed_move_before_commit(split):
    window, _, tab, single = [s["id"] for s in SAMPLE["surfaces"]]
    source = {"parent": single, "slot": "content"}
    dest = {"parent": window, "slot": "tabs"}
    command = _command(SAMPLE, "move", tab, source=source, destination=dest, before=None)
    before = split.snapshot()
    for patch in (
        {"source": []},
        {"destination": dest | {"extra": 1}},
        {"source": {"parent": single}},
        {"destination": None},
        {"before": False},
        {"target": []},
        {"action": {}},
        {"catalog": True},
        {"revision": -1},
        {"extra": None},
    ):
        assert dispatch(split, json.dumps(command | patch)).error == "INVALID_COMMAND"
    for key in command:
        incomplete = {k: v for k, v in command.items() if k != key}
        if key == "request":
            with pytest.raises(MissingRequestError):
                dispatch(split, json.dumps(incomplete))
        else:
            assert dispatch(split, json.dumps(incomplete)).error == "INVALID_COMMAND"
    for patch in ({"desktop": "9" * 32}, {"before": single}, {"source": None}):
        assert dispatch(split, json.dumps(command | patch)).error == "STALE_TARGET"
    assert split.snapshot() is before


async def test_only_one_desktop_protocol_and_isolated_connections(tmp_path):
    (tmp_path / "app.js").write_text("export default {}")
    registry = Registry(
        None, {"note": tmp_path}, applications=APPS, static_modules={"note": "app.js"}
    )
    path = "/observer/desktop/v1"
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        origin = str(client.make_url("/").origin())
        with pytest.raises(WSServerHandshakeError) as error:
            await client.ws_connect(path, origin="https://example.invalid")
        assert error.value.status == 403
        for version in (2, 3, 4):
            with pytest.raises(WSServerHandshakeError) as missing:
                await client.ws_connect(f"/observer/desktop/v{version}", origin=origin)
            assert missing.value.status == 404
        async with (
            client.ws_connect(path, origin=origin) as a,
            client.ws_connect(path, origin=origin) as b,
        ):
            initial = await a.receive_json()
            second = await b.receive_json()
            assert initial["schema"] == second["schema"] == 1
            launch = _command(initial, "launch", initial["applications"][0]["entry"])
            await b.send_json(launch)
            assert (await b.receive_json()) == second | {
                "receipt": {"request": 1, "error": "STALE_TARGET"}
            }
            await a.send_json(launch)
            first = await a.receive_json()
            app = first["apps"][0]["id"]
            await a.send_json(_command(first, "newWindow", app))
            opened = await a.receive_json()
            assert opened["slots"][0]["children"] == [
                s["id"] for s in opened["surfaces"] if s["role"] == "window/v1"
            ]
            assert len(opened["slots"][0]["children"]) == 2
            for name in ("newWindow", "newTab"):
                await a.send_json(
                    dict(request=1, catalog=opened["catalog"], revision=2, action=name, target=app)
                )
                assert (await a.receive_json()) == {
                    **opened,
                    "receipt": {"request": 1, "error": "INVALID_COMMAND"},
                }


def test_every_command_has_strict_shape_and_atomic_rejections(monkeypatch):
    ids = iter(UUID(i * 32) for i in "03456789abcd")
    for module in ("state", "changes"):
        monkeypatch.setattr(f"ghrah_observer_backend.desktop.{module}.uuid4", lambda: next(ids))
    root = Node("project", "a", "subject", "1" * 32, "/components/subject/project.js", "main", None)
    desktop = Desktop(
        Catalog(1, (EDITOR, root)),
        applications=APPS,
        lenders=frozenset({"subject"}),
    )
    operations = json.loads((CONTRACTS / "desktop-commands.json").read_text())
    assert {op["action"] for op in operations} == DECODERS.keys()
    for request, op in enumerate(operations):
        before = desktop.snapshot()
        cmd = _command(encode(before), **op) | {"request": request}
        for field in cmd.keys() - {"request"}:
            bad = cmd.copy()
            del bad[field]
            receipt = dispatch(desktop, json.dumps(bad))
            assert (receipt.request, receipt.error) == (request, "INVALID_COMMAND")
            assert desktop.snapshot() is before
        for patch, reason in (
            ({"unknown": True}, "INVALID_COMMAND"),
            ({"revision": before.revision + 1}, "STALE_REVISION"),
            ({"catalog": 0}, "STALE_REVISION"),
            ({"target": "absent"}, "STALE_TARGET"),
        ):
            receipt = dispatch(desktop, json.dumps(cmd | patch))
            assert (receipt.request, receipt.error) == (request, reason)
            assert desktop.snapshot() is before
        receipt = dispatch(desktop, json.dumps(cmd))
        assert (receipt.request, receipt.error) == (request, None)
        assert desktop.snapshot().revision == before.revision + 1


@pytest.mark.parametrize(
    "invalid",
    [
        "{",
        "null",
        "{}",
        "[]",
        '{"request":null}',
        '{"request":true}',
        '{"request":-1}',
        '{"request":9007199254740992}',
        b"binary",
    ],
)
async def test_unaddressable_frame_closes_only_its_connection(tmp_path, invalid):
    registry = Registry(None, {})
    path = "/observer/desktop/v1"
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        origin = str(client.make_url("/").origin())
        async with (
            client.ws_connect(path, origin=origin) as a,
            client.ws_connect(path, origin=origin) as b,
        ):
            initial = await a.receive_json()
            other = await b.receive_json()
            await a.send_json({"request": 0})
            assert await a.receive_json() == initial | {
                "receipt": {"request": 0, "error": "INVALID_COMMAND"}
            }
            if isinstance(invalid, bytes):
                await a.send_bytes(invalid)
            else:
                await a.send_str(invalid)
            assert (await a.receive(timeout=2)).data == 1008
            await b.send_json(_command(other, "launch", "@preferences"))
            assert (await b.receive_json())["receipt"] == {"request": 1, "error": None}
