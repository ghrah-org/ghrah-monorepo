# SPDX-License-Identifier: Apache-2.0
"""验证同源桌面连接与受信适配器之间的双向生命周期。"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from ghrah_kernel.integration.identity import Subject
from ghrah_observer_backend.desktop.native import Operation, Signal, WindowEvent
from ghrah_observer_backend.registry import Registry
from ghrah_observer_backend.server import application


@asynccontextmanager
async def _server(root, adapter):
    (root / "gui.js").touch()
    registry = Registry(None, {"gui": root})
    registry.admit("gui", "gui-domain")
    await registry.publish(
        SimpleNamespace(
            principal=Subject("ghrah", "gui", "service").ref, caller_domain_id="gui-domain"
        ),
        {"component": "gui", "node": "gui", "module": "gui.js", "routes": [], "slots": []},
    )
    entry = registry.catalog().nodes[0].publication
    async with (
        asyncio.timeout(5),
        TestClient(TestServer(application(registry, root, adapters={entry: adapter}))) as client,
    ):
        yield client, registry, entry


async def _send(socket, before, action, target, error=None):
    request = {
        "desktop": before["desktop"],
        "catalog": before["catalog"],
        "revision": before["revision"],
        "request": 1,
        "action": action,
        "target": target,
    }
    await socket.send_json(request)
    result = await socket.receive_json()
    assert result["receipt"] == {"request": 1, "error": error}
    return result


async def _connect(client):
    return await client.ws_connect(
        "/observer/desktop/v1", origin=str(client.make_url("/").origin())
    )


async def test_task_and_window_lifetimes_are_scoped_to_each_desktop(tmp_path):
    ports = asyncio.Queue()
    disposed = asyncio.Queue()

    async def adapter(port):
        await ports.put(port)
        try:
            await asyncio.Event().wait()
        finally:
            await disposed.put(port)

    async with _server(tmp_path, adapter) as (client, registry, entry):
        a, b = await _connect(client), await _connect(client)
        first, second = await a.receive_json(), await b.receive_json()
        assert first["native"] == second["native"] == [entry]
        starting = await _send(a, first, "launch", entry)
        assert starting["sessions"][0]["phase"] == "starting" and not starting["surfaces"]
        left = await ports.get()
        await _send(b, second, "launch", entry)
        right = await ports.get()
        await left.report(Signal.STARTED)
        running = await a.receive_json()
        assert running["revision"] == starting["revision"]
        assert running["sessions"][0]["phase"] == "running"
        await left.report(WindowEvent(1, Operation.MAP, 1, "Scene"))
        mapped = await a.receive_json()
        window = mapped["surfaces"][0]["id"]
        await left.report(WindowEvent(2, Operation.RENAME, 1, "Changed"))
        renamed = await a.receive_json()
        assert renamed["revision"] == mapped["revision"]
        assert renamed["sessions"][0]["windows"] == [
            {"surface": window, "mapping": 1, "title": "Changed", "close": None}
        ]
        await _send(a, renamed, "withdraw", window, "INVALID_COMMAND")
        pending = await _send(a, renamed, "close", window)
        assert pending["sessions"][0]["windows"][0]["close"] == "pending"
        await left.report(WindowEvent(3, Operation.WITHDRAW, 1))
        empty = await a.receive_json()
        assert not empty["surfaces"] and len(empty["apps"]) == 1
        await _send(a, empty, "show", empty["apps"][0]["id"], "STALE_TARGET")
        await _send(a, empty, "exit", empty["apps"][0]["id"])
        # 已失效的关窗意图即使排在前面也不应再交付。
        assert (await left.receive()).mapping is None
        await a.close()
        assert await disposed.get() is left
        await right.report(Signal.STARTED)
        assert (await b.receive_json())["sessions"][0]["phase"] == "running"
        await registry.withdraw("gui-domain")
        revoked = await b.receive_json()
        assert revoked["native"] == revoked["apps"] == revoked["sessions"] == []
        assert await disposed.get() is right
        assert await right.report(Signal.EXITED) is None
        await b.close()


@pytest.mark.parametrize("crash", [True, False])
async def test_unconfirmed_exit_preserves_instance_after_provider_stops(tmp_path, crash):
    async def adapter(port):
        await port.report(Signal.STARTED)
        await port.report(WindowEvent(1, Operation.MAP, 1))
        intent = await port.receive()
        assert intent.mapping is None
        if crash:
            raise RuntimeError("模拟显示提供方异常")

    async with _server(tmp_path, adapter) as (client, _, entry):
        socket = await _connect(client)
        await _send(socket, await socket.receive_json(), "launch", entry)
        await socket.receive_json()
        opened = await socket.receive_json()
        app = opened["apps"][0]["id"]
        pending = await _send(socket, opened, "exit", app)
        assert pending["sessions"][0]["exit"] == "pending"
        lost = await socket.receive_json()
        assert lost["sessions"][0]["phase"] == "display_lost" and not lost["surfaces"]
        unknown = await socket.receive_json()
        assert unknown["revision"] == lost["revision"] and unknown["apps"] == opened["apps"]
        assert unknown["sessions"][0]["exit"] == "unknown"
        await socket.close()
