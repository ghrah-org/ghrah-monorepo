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

MAX_PENDING = 16
SEND_TIMEOUT = 10


async def serve_desktop(
    request: web.Request,
    registry: Registry,
    *,
    lenders: frozenset[str],
    adapters: Adapters,
    programs: tuple[Program, ...],
    displays: Displays,
    tabbed: frozenset[str] = frozenset(),
    borrow_hosts: frozenset[str] = frozenset(),
    borrow_programs: frozenset[str] = frozenset(),
) -> web.WebSocketResponse:
    """一个连接一张桌面。会话状态变化即推送，无需等待下一次结构修订。"""
    if request.headers.get("Origin") != f"{request.scheme}://{request.host}":
        raise web.HTTPForbidden()
    socket = web.WebSocketResponse(heartbeat=20, max_msg_size=4096)
    await socket.prepare(request)
    close_code = 1000
    catalog = replace(registry.catalog(), programs=programs)
    native = frozenset(catalog.roots.intersection(adapters))
    desktop = Desktop(
        catalog,
        lenders=lenders,
        applications=registry.applications,
        tabbed=tabbed,
        native_entries=native,
        borrow_hosts=borrow_hosts,
        borrow_programs=borrow_programs,
    )
    outgoing: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=MAX_PENDING)

    async def send() -> None:
        while True:
            payload = await outgoing.get()
            try:
                async with asyncio.timeout(SEND_TIMEOUT):
                    await socket.send_json(payload)
            except TimeoutError:
                await socket.close(code=1013)
                return

    async def update(
        *, message: str | None = None, event: tuple[str, NativeFact] | None = None
    ) -> None:
        # 同一事件循环内从读取到入队不挂起。满队列时先停止接纳，不覆盖旧回执。
        if socket.closed:
            return
        if outgoing.full():
            writer.cancel()
            await socket.close(code=1013)
            return
        before = desktop.snapshot()
        desktop.reconcile(replace(registry.catalog(), programs=programs))
        failure = None
        if event is not None:
            instance, fact = event
            session = desktop.snapshot().session(instance)
            if session is not None:
                error = desktop.observe(instance, fact)
                if error is None and fact is Signal.START_FAILED:
                    failure = next(a.entry for a in before.topology.instances if a.id == instance)
        receipt = dispatch(desktop, message) if message is not None else None
        snapshot = desktop.snapshot()
        if receipt is None and snapshot is before:
            return
        bindings.sync(snapshot)
        outgoing.put_nowait(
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
                outgoing.put_nowait(encode(desktop.snapshot()))
                writer = tasks.create_task(send())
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
                    writer.cancel()
                    bindings.close()
        except* ConnectionError:
            pass
        finally:
            await socket.close(code=close_code)
    return socket
