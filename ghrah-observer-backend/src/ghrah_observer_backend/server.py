# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Observer 的同源 HTTP 边界与目录通知。"""

import json
from contextlib import aclosing
from functools import partial
from pathlib import Path
from uuid import uuid4

from aiohttp import web

from .catalog import Program
from .desktop.adapter import Adapters
from .desktop.display import Displays
from .desktop.socket import serve_desktop
from .entity.context import RegistryError
from .gateway import dispatch
from .registration import DEFAULT_REQUEST_BODY_BYTES
from .registry import Registry


def _check_schema(request: web.Request) -> None:
    if request.query.getall("schema", ["1"]) != ["1"]:
        raise web.HTTPBadRequest(text="目录只支持单个 schema=1")


async def _directory(registry: Registry, request: web.Request) -> web.Response:
    _check_schema(request)
    return web.json_response(registry.snapshot(), headers={"Cache-Control": "no-store"})


async def _events(registry: Registry, request: web.Request) -> web.StreamResponse:
    _check_schema(request)
    response = web.StreamResponse(
        headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"}
    )
    await response.prepare(request)
    try:
        async with aclosing(registry.snapshots()) as snapshots:
            async for snapshot in snapshots:
                if snapshot is None:
                    await response.write(b": heartbeat\n\n")
                else:
                    await response.write(f"data: {json.dumps(snapshot)}\n\n".encode())
    except ConnectionError, OSError:
        pass
    return response


def application(
    registry: Registry,
    shell: Path,
    theme_css: Path | None = None,
    *,
    lenders: frozenset[str] = frozenset(),
    tabbed: frozenset[str] = frozenset(),
    adapters: Adapters | None = None,
    programs: Adapters | None = None,
    borrow_hosts: frozenset[str] = frozenset(),
    borrow_programs: frozenset[str] = frozenset(),
) -> web.Application:
    """提供 Web 壳、组件产物、目录和动态路由。"""
    app = web.Application(client_max_size=DEFAULT_REQUEST_BODY_BYTES)
    revalidate = {"Cache-Control": "no-cache"}

    async def index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(shell / "index.html", headers=revalidate)

    async def theme(_request: web.Request) -> web.StreamResponse:
        if theme_css is None:
            return web.Response(text="", content_type="text/css")
        return web.FileResponse(theme_css, headers={**revalidate, "Content-Type": "text/css"})

    async def static(request: web.Request) -> web.FileResponse:
        asset = request.match_info["asset"]
        if asset not in {"app.js", "style.css", "vue.js"}:
            raise web.HTTPNotFound()
        return web.FileResponse(shell / asset, headers=revalidate)

    async def module(request: web.Request) -> web.FileResponse:
        item = registry.visible(request.match_info["component"])
        if (
            item is None
            or item.component in registry.applications.incompatible
            or request.match_info["asset"] not in (item.module_asset, item.module)
        ):
            raise web.HTTPNotFound()
        try:
            path = registry.artifacts.path(item.component, item.module)
        except RegistryError as exc:
            raise web.HTTPNotFound() from exc
        return web.FileResponse(path, headers=revalidate)

    displays = Displays()
    bindings = dict(adapters or {})
    launchers = []
    for title, adapter in (programs or {}).items():
        program = Program(uuid4().hex, title)
        launchers.append(program)
        bindings[program.publication] = adapter
    app.router.add_get("/observer/display/v1", displays.serve)
    app.router.add_get(
        "/observer/desktop/v1",
        partial(
            serve_desktop,
            registry=registry,
            lenders=lenders,
            tabbed=tabbed,
            adapters=bindings,
            programs=tuple(launchers),
            displays=displays,
            borrow_hosts=borrow_hosts,
            borrow_programs=borrow_programs,
        ),
    )
    app.router.add_get("/desktop", index)
    app.router.add_get("/", index)
    app.router.add_get("/shell/theme.css", theme)
    app.router.add_get("/shell/{asset}", static)
    app.router.add_get("/components/{component}/{asset}", module)
    app.router.add_get("/observer/directory", partial(_directory, registry))
    app.router.add_get("/observer/events", partial(_events, registry))
    app.router.add_route("*", "/api/{path:.+}", partial(dispatch, registry))
    return app
