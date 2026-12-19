# SPDX-License-Identifier: Apache-2.0
"""同一连接串行提交目录、浏览器命令和受信适配器事实。"""

import asyncio
from dataclasses import replace

from aiohttp import WSMsgType, web

from ..catalog import Program
from ..registry import Registry
from .adapter import Adapters, Bindings
from .display import Displays
from .native import NativeFact, NativeSession, Signal
from .protocol import MissingRequestError, dispatch, encode
from .state import Desktop


async def serve_desktop(
    request: web.Request,
    registry: Registry,
    *,
    lenders: frozenset[str],
    adapters: Adapters,
    programs: tuple[Program, ...],
    displays: Displays,
) -> web.WebSocketResponse:
    """一个连接一张桌面。会话状态变化即推送，无需等待下一次结构修订。"""
    if request.headers.get("Origin") != f"{request.scheme}://{request.host}":
        raise web.HTTPForbidden()
    socket = web.WebSocketResponse(heartbeat=20, max_msg_size=4096)
    await socket.prepare(request)
    close_code = 1000
    catalog = replace(registry.catalog(), programs=programs)
    native = frozenset(catalog.roots.intersection(adapters))
    desktop = Desktop(catalog, lenders=lenders, native_entries=native)
    lock = asyncio.Lock()

    async def update(
        *, message: str | None = None, event: tuple[str, NativeFact] | None = None
    ) -> None:
        async with lock:
            before = desktop.snapshot()
            desktop.reconcile(replace(registry.catalog(), programs=programs))
            failure = None
            if event is not None:
                instance, fact = event
                session = desktop.snapshot().session(instance)
                if session is not None:
                    error = desktop.observe(instance, fact)
                    if error is None and fact is Signal.START_FAILED:
                        failure = next(
                            a.entry for a in before.topology.instances if a.id == instance
                        )
            receipt = dispatch(desktop, message) if message is not None else None
            snapshot = desktop.snapshot()
            if receipt is None and snapshot is before:
                return
            bindings.sync(snapshot)
            await socket.send_json(
                encode(snapshot, receipt, launch_failed=failure, streams=bindings.streams())
            )

    async def report(instance: str, fact: NativeFact) -> NativeSession | None:
        await update(event=(instance, fact))
        return desktop.snapshot().session(instance)

    with registry.changes() as changed:

        async def publish() -> None:
            while True:
                await changed.wait()
                changed.clear()
                await update()

        try:
            async with asyncio.TaskGroup() as tasks:
                bindings = Bindings(adapters, report, tasks, displays)
                await socket.send_json(encode(desktop.snapshot()))
                watcher = tasks.create_task(publish())
                try:
                    async for message in socket:
                        if message.type != WSMsgType.TEXT:
                            close_code = 1008
                            break
                        try:
                            await update(message=message.data)
                        except MissingRequestError:
                            close_code = 1008
                            break
                finally:
                    watcher.cancel()
                    bindings.close()
        except* ConnectionError:
            pass
        finally:
            await socket.close(code=close_code)
    return socket
