# SPDX-License-Identifier: Apache-2.0
"""独立桌面、精确关窗、撤回与发布身份一致性。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer
from ghrah_kernel.integration.identity import Subject
from ghrah_observer_backend.desktop.protocol import dispatch, encode
from ghrah_observer_backend.desktop.state import Action, Command, Desktop
from ghrah_observer_backend.server import application
from registry_fixture import Registry

CONTRACT = Path(__file__).parents[2] / "contracts/observer/desktop-v1.json"


async def _publish(registry, key, tmp_path):
    domain = key + "-domain"
    module = key + ".js"
    (tmp_path / module).touch()
    await registry.admit(key, domain)
    context = SimpleNamespace(
        principal=Subject("ghrah", key, "service").ref, caller_domain_id=domain
    )
    await registry.publish(
        context,
        {
            "component": key,
            "node": key,
            "module": module,
            "routes": [],
            "slots": ["composer"] if key == "room" else [],
        },
    )
    return next(node.publication for node in registry.catalog().nodes if node.component == key)


def _command(snapshot, action, target):
    return {
        "desktop": snapshot["desktop"],
        "request": snapshot["revision"] + 1,
        "action": action,
        "target": target,
        "catalog": snapshot["catalog"],
        "revision": snapshot["revision"],
    }


def _apply(desktop, action, target, error=None):
    command = _command(encode(desktop.snapshot()), action, target)
    receipt = dispatch(desktop, json.dumps(command))
    result = encode(desktop.snapshot(), receipt)
    assert result["receipt"] == {"request": command["request"], "error": error}
    return result


async def test_contract_and_child_launch_rejected(tmp_path, monkeypatch):
    sample = json.loads(CONTRACT.read_text())
    registry = Registry(
        None,
        {"room": tmp_path, "composer": tmp_path},
        {"composer": {"parent": "room", "slot": "composer"}},
    )
    entry = await _publish(registry, "room", tmp_path)
    child = await _publish(registry, "composer", tmp_path)
    from uuid import UUID

    ids = iter(UUID(str(i) * 32) for i in (0, 3, 4, 5))
    for module in ("state", "changes"):
        monkeypatch.setattr(f"ghrah_observer_backend.desktop.{module}.uuid4", lambda: next(ids))
    desktop = Desktop(registry.catalog(), tabbed=frozenset({"room"}))
    assert _apply(desktop, "launch", child, "STALE_TARGET")["apps"] == []
    actual = _apply(desktop, "launch", entry)
    for node, expected in zip(
        actual["directory"]["nodes"], sample["directory"]["nodes"], strict=True
    ):
        assert node["module"].startswith(expected["module"][:-3] + "-")
        node.update(module=expected["module"], publication=expected["publication"])
    assert actual["apps"][0]["entry"] == entry
    assert actual["applications"][0]["entry"] == entry
    actual["applications"][0]["entry"] = sample["applications"][0]["entry"]
    actual["apps"][0]["entry"] = sample["apps"][0]["entry"]
    for surface in actual["surfaces"]:
        assert surface["publication"] == entry
        surface["publication"] = sample["apps"][0]["entry"]
    assert actual == sample
    assert registry.snapshot()["nodes"][0]["publication"] == entry


async def test_zero_windows_late_close_and_exit(tmp_path):
    registry = Registry(None, {"room": tmp_path})
    entry = await _publish(registry, "room", tmp_path)
    desktop, other = Desktop(registry.catalog()), Desktop(registry.catalog())
    launched = _apply(desktop, "launch", entry)
    first = launched["apps"][0]
    window = launched["surfaces"][0]["id"]
    second = _apply(other, "launch", entry)["apps"][0]
    assert first["id"] != second["id"]
    _apply(other, "exit", first["id"], "STALE_TARGET")
    old = _command(encode(desktop.snapshot()), "close", window)
    closed = _apply(desktop, "close", window)
    assert closed["apps"] == [first] and closed["slots"][0]["children"] == []
    reopened = _apply(desktop, "show", first["id"])["apps"][0]
    assert reopened == first and desktop.snapshot().topology.windows_of(first["id"])[0] != window
    assert dispatch(desktop, json.dumps(old)).error == "STALE_REVISION"
    _apply(desktop, "close", window, "STALE_TARGET")
    assert encode(desktop.snapshot())["apps"] == [reopened]
    assert _apply(desktop, "exit", first["id"])["apps"] == []
    assert encode(other.snapshot())["apps"] == [second]
    assert _apply(desktop, "launch", entry)["apps"][0]["id"] != first["id"]


async def test_republication_same_domain_same_module_invalidates_old_instance(tmp_path):
    registry = Registry(None, {"room": tmp_path})
    entry = await _publish(registry, "room", tmp_path)
    desktop = Desktop(registry.catalog())
    before = registry.snapshot()
    first = _apply(desktop, "launch", entry)
    old = _command(first, "exit", first["apps"][0]["id"])
    await registry.withdraw("room-domain")
    replacement = await _publish(registry, "room", tmp_path)
    assert replacement != entry
    after = registry.snapshot()
    assert after["revision"] == before["revision"] + 2
    assert after["nodes"] == [before["nodes"][0] | {"publication": replacement}]
    previous = desktop.snapshot()
    assert previous.topology.instances and previous == desktop.snapshot()
    desktop.reconcile(registry.catalog())
    desktop.reconcile(previous.catalog)
    receipt = dispatch(desktop, json.dumps(old))
    changed = encode(desktop.snapshot(), receipt)
    assert changed["apps"] == []
    assert changed["receipt"]["error"] == "STALE_REVISION"
    _apply(desktop, "launch", entry, "STALE_TARGET")


async def test_socket_origin_empty_desktop_invalid_commands_and_push(tmp_path):
    registry = Registry(None, {"room": tmp_path})
    path = "/observer/desktop/v1"
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        with pytest.raises(WSServerHandshakeError) as error:
            await client.ws_connect(path, origin="https://example.invalid")
        assert error.value.status == 403
        async with client.ws_connect(path, origin=str(client.make_url("/").origin())) as socket:
            initial = await socket.receive_json()
            assert initial["apps"] == initial["directory"]["nodes"] == []
            for invalid in [
                {"request": 1},
                {"request": 2, "desktop": []},
                {"request": 3, "desktop": None},
                _command(initial, "launch", "@preferences") | {"revision": False},
            ]:
                await socket.send_json(invalid)
                assert (await socket.receive_json())["receipt"]["error"] == "INVALID_COMMAND"
            entry = await _publish(registry, "room", tmp_path)
            current = await socket.receive_json()
            await socket.send_json(_command(current, "launch", entry))
            assert (await socket.receive_json())["apps"][0]["entry"] == entry
            await registry.withdraw("room-domain")
            assert (await socket.receive_json())["apps"] == []


def test_snapshot_does_not_run_commands_or_mutate_previous_state():
    from ghrah_observer_backend.catalog import Catalog

    desktop = Desktop(Catalog(0, ()))
    assert desktop.execute(Command(0, 0, Action.LAUNCH, "@preferences")) is None
    first = desktop.snapshot()
    app = first.topology.instances[0]
    (window,) = first.topology.windows_of(app.id)
    assert desktop.execute(Command(0, 1, Action.CLOSE, window)) is None
    assert first.topology.windows_of(app.id) == (window,)
    closed = desktop.snapshot()
    assert closed.revision == 2 and not closed.topology.windows_of(app.id)
    for extra in ({"unknown": True}, {"catalog": -1}, {"action": []}):
        cmd = _command(encode(closed), "show", app.id) | extra
        assert dispatch(desktop, json.dumps(cmd)).error == "INVALID_COMMAND"
        assert desktop.snapshot() == closed


async def test_backpressure_does_not_block_withdrawal(tmp_path, monkeypatch):
    """阻塞命令回执的发送，目录撤回仍须提交，恢复后按原顺序收到两个快照。"""
    import asyncio

    from aiohttp import web

    registry = Registry(None, {"room": tmp_path})
    entry = await _publish(registry, "room", tmp_path)
    sending, resume, removed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    send = web.WebSocketResponse.send_json
    reconcile = Desktop.reconcile

    async def slow(socket, payload):
        if "receipt" in payload:
            sending.set()
            await resume.wait()
        await send(socket, payload)

    def observe(desktop, catalog):
        reconcile(desktop, catalog)
        if not desktop.snapshot().catalog.nodes:
            removed.set()

    monkeypatch.setattr(web.WebSocketResponse, "send_json", slow)
    monkeypatch.setattr(Desktop, "reconcile", observe)
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        origin = str(client.make_url("/").origin())
        async with client.ws_connect("/observer/desktop/v1", origin=origin) as socket:
            initial = await socket.receive_json()
            await socket.send_json(_command(initial, "launch", entry))
            try:
                await asyncio.wait_for(sending.wait(), timeout=1)
                await registry.withdraw("room-domain")
                await asyncio.wait_for(removed.wait(), timeout=0.5)
            finally:
                resume.set()
            receipt = await socket.receive_json(timeout=1)
            assert receipt["receipt"] == {"request": 1, "error": None}
            assert receipt["apps"][0]["entry"] == entry
            latest = await socket.receive_json(timeout=1)
            assert "receipt" not in latest and not latest["apps"]
            assert latest["directory"]["nodes"] == []


@pytest.mark.parametrize("overflow", [False, True])
async def test_slow_connection_stops_and_releases_writer(tmp_path, monkeypatch, overflow):
    """发送超时或积压达到上限时明确断开，关闭任务不遗留。"""
    import asyncio

    from aiohttp import web
    from ghrah_observer_backend.desktop import socket as transport

    registry = Registry(None, {})
    blocked, stopped = asyncio.Event(), asyncio.Event()
    send = web.WebSocketResponse.send_json

    async def slow(socket, payload):
        if "receipt" not in payload:
            return await send(socket, payload)
        blocked.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(transport, "MAX_PENDING", 1)
    if not overflow:
        monkeypatch.setattr(transport, "SEND_TIMEOUT", 0.05)
    monkeypatch.setattr(web.WebSocketResponse, "send_json", slow)
    async with TestClient(TestServer(application(registry, tmp_path))) as client:
        origin = str(client.make_url("/").origin())
        async with client.ws_connect("/observer/desktop/v1", origin=origin) as socket:
            await socket.receive_json()
            await socket.send_json({"request": 1})
            await asyncio.wait_for(blocked.wait(), timeout=1)
            if overflow:
                await socket.send_json({"request": 2})
                await socket.send_json({"request": 3})
            assert (await socket.receive(timeout=2)).data == 1013
            await asyncio.wait_for(stopped.wait(), timeout=1)
