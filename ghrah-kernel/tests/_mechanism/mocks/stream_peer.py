# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Ability 的独立 Caller 会话消费通道安装事件并读写数据。"""

import asyncio

from ghrah_kernel.channel_endpoint import DataEndpoint
from ghrah_kernel.client import RemoteError


class StreamPeer:
    def __init__(self, caller):
        self.caller = caller
        self.channels: dict[str, dict] = {}
        self.direct: dict[str, DataEndpoint] = {}
        self.changed = asyncio.Event()

    async def receive(self):
        while True:
            try:
                event = await self.caller.wait_event(timeout_ms=1000)
            except RemoteError as exc:
                if exc.code == "WAIT_TIMEOUT":
                    continue
                raise
            if event["type"] == "channel_installed":
                self.channels[event["channel_id"]] = event
                self.changed.set()

    async def command(self, arguments):
        if arguments["op"] == "status":
            return {"channels": list(self.channels)}
        if arguments["op"] == "disconnect":
            await self.caller.aclose()
            return {"disconnected": True}
        channel = arguments["channel_id"]
        async with asyncio.timeout(1):
            while channel not in self.channels:
                self.changed.clear()
                await self.changed.wait()
        handle = self.channels[channel]["handle_id"]
        if arguments["op"] == "read":
            result = await self.caller.read(
                handle,
                arguments.get("max_bytes", 16384),
                timeout_ms=arguments.get("timeout_ms", 1000),
            )
            return {"hex": result.data.hex(), "eof": result.eof}
        if arguments["op"] == "write":
            count = await self.caller.write(
                handle,
                bytes.fromhex(arguments["hex"]),
                timeout_ms=arguments.get("timeout_ms", 1000),
            )
            return {"accepted_bytes": count}
        if arguments["op"] in ("direct-claim", "direct-write"):
            try:
                if channel not in self.direct:
                    self.direct[channel] = await self.caller.receive_channel(self.channels[channel])
                if arguments["op"] == "direct-claim":
                    return {"claimed": True}
                await self.direct[channel].write(b"x" * arguments["size"])
            except OSError, RemoteError:
                return {"stopped": True}
            return {"size": arguments["size"]}
        if arguments["op"] == "close":
            endpoint = self.direct.pop(channel, None)
            if endpoint is None:
                await self.caller.close(handle)
            else:
                await endpoint.aclose()
            self.channels.pop(channel)
            return {"closed": True}
        raise ValueError("未知流控制命令")
