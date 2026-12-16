# SPDX-License-Identifier: Apache-2.0
"""逐窗连接的绑定、背压、输入坐标代次和映射回收。"""

import asyncio
import struct
from contextlib import asynccontextmanager

import pytest
from aiohttp import WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer
from ghrah_observer_backend.desktop.display import Displays, Input
from ghrah_observer_backend.linux.blender import programs
from ghrah_observer_backend.linux.x11 import packet


@asynccontextmanager
async def _server():
    displays = Displays()
    app = web.Application()
    app.router.add_get("/display", displays.serve)
    async with asyncio.timeout(5), TestClient(TestServer(app)) as client:
        yield client, displays


async def _bind(client, token):
    ws = await client.ws_connect("/display", origin=str(client.make_url("/").origin()))
    await ws.send_str(token)
    return ws


async def test_only_current_view_can_input_after_frame_confirmation():
    events = asyncio.Queue()

    def sink(mapping, event):
        events.put_nowait((mapping, event))

    async with _server() as (client, displays):
        with pytest.raises(WSServerHandshakeError) as error:
            await client.ws_connect("/display", origin="https://example.invalid")
        assert error.value.status == 403
        unknown = await _bind(client, "0" * 32)
        assert (await unknown.receive()).type == WSMsgType.CLOSE
        channel = displays.open(3, sink)
        ws = await _bind(client, channel.token)
        assert await events.get() == (3, Input("pause", value=0))
        second = await _bind(client, channel.token)
        assert (await second.receive()).type == WSMsgType.CLOSE
        channel.publish(100, 50, b"frame1")
        first = await ws.receive_bytes()
        assert first == struct.pack("!IHH", 1, 100, 50) + b"frame1"
        await ws.send_json([1, "button", 1, 1])
        for i in range(100):
            channel.publish(100, 50, bytes([i]))
        await ws.send_json([1, "ready"])
        assert await ws.receive_bytes() == first[:8] + bytes([99])
        await ws.send_json([1, "move", 99, 49])
        assert await events.get() == (3, Input("move", 99, 49))
        channel.resize(40, 30)
        assert await events.get() == (3, Input("release"))
        await ws.send_json([1, "move", 1, 2])
        await ws.send_json([1, "ready"])
        channel.publish(40, 30, b"resized")
        assert await ws.receive_bytes() == struct.pack("!IHH", 2, 40, 30) + b"resized"
        await ws.send_json([2, "ready"])
        await ws.send_json([1, "key", "F12", 1])
        await ws.send_json([2, "key", "Home", 1])
        assert await events.get() == (3, Input("key", "Home", 1))
        displays.revoke(channel)
        assert await events.get() == (3, Input("release"))
        assert (await ws.receive()).type == WSMsgType.CLOSE
        expired = await _bind(client, channel.token)
        assert (await expired.receive()).type == WSMsgType.CLOSE
        assert events.empty()


@pytest.mark.parametrize(
    "invalid",
    [
        ["move", True, 0],
        ["move", 100, 49],
        ["move", 0, -1],
        ["key", "Home", True],
        ["button", 5, 1],
        ["close"],
        ["pause", 1],
        ["move", 1.2, 1],
    ],
)
async def test_invalid_input_releases_capture_and_allows_reconnect(invalid):
    events = []
    async with _server() as (client, displays):
        channel = displays.open(7, lambda _, event: events.append(event))
        channel.publish(100, 50, b"cached")
        ws = await _bind(client, channel.token)
        first = await ws.receive_bytes()
        await ws.send_json([1, "ready"])
        await ws.send_json([1, *invalid])
        assert (await ws.receive()).type == WSMsgType.CLOSE
        assert events == [Input("pause"), Input("release"), Input("pause", value=1)]
        new = await _bind(client, channel.token)
        assert await new.receive_bytes() == first
        # 客户端不确认当前帧也必须能撤回。
        channel.publish(100, 50, b"next")
        displays.revoke(channel)
        assert (await new.receive()).type == WSMsgType.CLOSE


def test_linux_display_is_opt_in_and_never_accepts_browser_commands():
    assert programs(None) == {}
    for invalid in (True, {"bridge": "local", "xvfb": "Xvfb"}, {"command": "other"}):
        with pytest.raises(ValueError):
            programs(invalid)
    assert packet(4, Input("key", "F12", 1)) == struct.pack("!HBHH", 4, 2, 96, 1)
    assert packet(4, Input("key", "Home", 0)) == struct.pack("!HBHH", 4, 2, 110, 0)
    assert packet(4, Input("button", 2, 1)) == struct.pack("!HBHH", 4, 1, 3, 1)
    assert packet(4, Input("close")) == b""
    assert packet(4, Input("key", "Other", 1)) == b""
