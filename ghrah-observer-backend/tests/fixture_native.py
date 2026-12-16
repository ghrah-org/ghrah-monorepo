# SPDX-License-Identifier: Apache-2.0
"""浏览器测试使用真正的 Observer 服务，以标准输入控制隔离的适配器回放。"""

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from aiohttp.test_utils import TestServer
from ghrah_kernel.integration.identity import Subject
from ghrah_observer_backend.desktop.adapter import NativePort
from ghrah_observer_backend.desktop.native import (
    Inventory,
    Operation,
    Reply,
    RequestState,
    Signal,
    WindowEvent,
)
from ghrah_observer_backend.registry import Registry
from ghrah_observer_backend.server import application


async def _main() -> None:
    steps = asyncio.Queue[str]()

    async def replay(port: NativePort) -> None:
        if await steps.get() == "fail":
            await port.report(Signal.START_FAILED)
            return
        await port.report(Signal.STARTED)
        await port.report(WindowEvent(1, Operation.MAP, 1, "Scene"))
        await port.report(WindowEvent(2, Operation.MAP, 2, "Render"))
        assert await steps.get() == "rename"
        await port.report(WindowEvent(3, Operation.RENAME, 2, "Result"))
        for state in (RequestState.REFUSED, RequestState.UNKNOWN):
            intent = await port.receive()
            assert intent and intent.mapping == 2
            assert await steps.get() == "reply"
            await port.report(Reply(intent.request, state))
        assert await steps.get() == "withdraw"
        await port.report(WindowEvent(4, Operation.WITHDRAW, 2))
        session = await port.report(WindowEvent(6, Operation.RAISE, 1))
        assert session and session.waiting_for == 6
        assert await steps.get() == "sync"
        await port.report(Inventory(6, ((1, "Scene"), (5, "Result"))))
        assert await steps.get() == "lost"
        await port.report(Signal.DISPLAY_LOST)
        intent = await port.receive()
        assert intent and intent.mapping is None
        assert await steps.get() == "exit"
        await port.report(Signal.EXITED)

    shell = Path(__file__).resolve().parents[2] / "ghrah-observer-web/dist"
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "gui.js").write_text('throw Error("native entry imported as Web component")')
        registry = Registry(None, {"gui": root})
        registry.admit("gui", "gui-domain")
        await registry.publish(
            SimpleNamespace(
                principal=Subject("ghrah", "gui", "service").ref, caller_domain_id="gui-domain"
            ),
            {"component": "gui", "node": "gui", "module": "gui.js", "routes": [], "slots": []},
        )
        entry = registry.catalog().nodes[0].publication
        async with TestServer(application(registry, shell, adapters={entry: replay})) as server:
            print(server.make_url("/desktop"), flush=True)
            while line := await asyncio.to_thread(sys.stdin.readline):
                steps.put_nowait(line.strip())


if __name__ == "__main__":
    asyncio.run(_main())
