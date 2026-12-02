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

INPUT_ERRORS = {
    "INVALID_ARGUMENT": 400,
    "ACCESS_DENIED": 403,
    "NOT_FOUND": 404,
    "CONFLICT": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "REVISION_CONFLICT": 409,
}


def _error(code: str, status: int, effect: str = "PROVIDER_REPORTED_NO_EFFECT") -> web.Response:
    return web.json_response({"error": code, "effect": effect}, status=status)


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
        item = registry.visible(request.match_info["component"])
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
        arguments = {}
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin != f"{request.scheme}://{request.host}":
                return _error("INVALID_ORIGIN", 403)
            try:
                body = await request.read()
            except web.HTTPRequestEntityTooLarge:
                return _error("INVALID_ARGUMENT", 413)
            if body:
                if request.content_type != "application/json":
                    return _error("INVALID_ARGUMENT", 415)
                try:
                    arguments = json.loads(body.decode("utf-8"))
                    if not isinstance(arguments, dict):
                        return _error("INVALID_ARGUMENT", 400)
                    json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")
                except ValueError, RecursionError:
                    return _error("INVALID_ARGUMENT", 400)
        if registry.route(request.method, request.path) != match:
            return _error("ROUTE_UNAVAILABLE", 404)
        publication, route = match
        assert publication.handle is not None
        publication.acquire()
        try:
            return await _invoke(registry, publication.handle, route.action, arguments)
        finally:
            publication.release()

    app.router.add_get("/", index)
    app.router.add_get("/shell/{asset}", static)
    app.router.add_get("/components/{component}/{asset}", module)
    app.router.add_get("/observer/directory", directory)
    app.router.add_get("/observer/events", events)
    app.router.add_route("*", "/api/{path:.+}", dispatch)
    return app


async def _invoke(registry: Registry, handle: str, action: str, args: dict) -> web.Response:
    caller = registry.caller
    try:
        invocation = await caller.invoke(handle, action, args, timeout_ms=1500)
        try:
            result = await caller.wait(invocation)
        finally:
            await caller.close(invocation)
    except (RemoteError, OSError) as exc:
        return _error(getattr(exc, "code", "PROVIDER_UNAVAILABLE"), 503, "UNKNOWN")
    if result.error is not None or result.delivery_status != "DELIVERED":
        code = result.error.code if result.error else result.delivery_status
        return _error(code, INPUT_ERRORS.get(code, 503), result.effect_evidence)
    return web.json_response(result.value)
