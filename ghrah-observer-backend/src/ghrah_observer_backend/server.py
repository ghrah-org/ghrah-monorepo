# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Observer 的同源 HTTP 边界与目录通知。"""

import json
from contextlib import aclosing
from pathlib import Path

from aiohttp import web
from ghrah_kernel.client import RemoteError

from .registry import Registry


def application(registry: Registry, shell: Path) -> web.Application:
    """提供 Web 壳、组件产物、目录和动态路由。"""
    app = web.Application(client_max_size=16384)

    async def index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(shell / "index.html")

    async def static(request: web.Request) -> web.FileResponse:
        asset = request.match_info["asset"]
        if asset not in {"app.js", "style.css", "vue.js"}:
            raise web.HTTPNotFound()
        return web.FileResponse(shell / asset)

    async def module(request: web.Request) -> web.FileResponse:
        item = registry.publications.get(request.match_info["component"])
        if item is None or item.module.name != request.match_info["asset"]:
            raise web.HTTPNotFound()
        return web.FileResponse(item.module)

    async def directory(_request: web.Request) -> web.Response:
        return web.json_response(registry.snapshot(), headers={"Cache-Control": "no-store"})

    async def events(request: web.Request) -> web.StreamResponse:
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

    async def dispatch(request: web.Request) -> web.Response:
        match = registry.route(request.method, request.path)
        if match is None:
            return web.json_response({"error": "ROUTE_UNAVAILABLE"}, status=404)
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin != f"{request.scheme}://{request.host}":
                return web.json_response({"error": "INVALID_ORIGIN"}, status=403)
        publication, route = match
        publication.acquire()
        try:
            return await _invoke(registry, publication.handle, route.action)
        finally:
            publication.release()

    app.router.add_get("/", index)
    app.router.add_get("/shell/{asset}", static)
    app.router.add_get("/components/{component}/{asset}", module)
    app.router.add_get("/observer/directory", directory)
    app.router.add_get("/observer/events", events)
    app.router.add_route("*", "/api/{path:.+}", dispatch)
    return app


async def _invoke(registry: Registry, handle: str, action: str) -> web.Response:
    caller = registry.caller
    try:
        invocation = await caller.invoke(handle, action, {}, timeout_ms=1500)
        try:
            result = await caller.wait(invocation)
        finally:
            await caller.close(invocation)
    except (RemoteError, OSError) as exc:
        return web.json_response(
            {"error": getattr(exc, "code", "PROVIDER_UNAVAILABLE"), "effect": "UNKNOWN"},
            status=503,
        )
    if result.error is not None or result.delivery_status != "DELIVERED":
        return web.json_response(
            {
                "error": result.error.code if result.error else result.delivery_status,
                "effect": result.effect_evidence,
            },
            status=503,
        )
    return web.json_response(result.value)
