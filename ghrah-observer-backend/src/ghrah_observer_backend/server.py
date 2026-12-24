# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Observer 的同源 HTTP 边界与目录通知。"""

import json
from contextlib import aclosing
from pathlib import Path

from aiohttp import web

from .embedded import EmbeddedModules, catalog
from .forward import ForwardError, invoke
from .forward import error as _error
from .registry import DEFAULT_REQUEST_BODY_BYTES, Registry
from .uploads import upload


def application(
    registry: Registry,
    shell: Path,
    theme_css: Path | None = None,
    embedded: EmbeddedModules | None = None,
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
        if item is None or request.match_info["asset"] not in (item.module_asset, item.module.name):
            raise web.HTTPNotFound()
        return web.FileResponse(item.module, headers=revalidate)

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
        publication, route = match
        arguments = {}
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin != f"{request.scheme}://{request.host}":
                return _error("INVALID_ORIGIN", 403)
            if route.upload is None:
                try:
                    body = await request.clone(client_max_size=route.request_body_bytes).read()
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
        assert publication.handle is not None
        publication.acquire()
        try:
            if route.upload is not None:
                result = await upload(request, registry, publication, route)
            else:
                result = await invoke(
                    registry.caller,
                    publication.handle,
                    route.action,
                    arguments,
                    timeout_ms=route.timeout_ms,
                )
            return web.json_response(result)
        except ForwardError as exc:
            return exc.response()
        finally:
            publication.release()

    app.router.add_get("/", index)
    app.router.add_get("/shell/theme.css", theme)
    app.router.add_get("/shell/{asset}", static)
    app.router.add_get("/components/{component}/{asset}", module)
    app.router.add_get("/observer/directory", directory)
    app.router.add_get("/observer/events", events)
    if embedded is not None:
        app["embedded_modules"] = embedded
        app.router.add_get("/api/v1/agentconf/endpoints", catalog)
        app.router.add_get("/api/v1/ability-package-groups", catalog)
        for prefix in ("/api/v1/evolution", "/api/v1/quality"):
            app.router.add_route("*", f"{prefix}{{tail:.*}}", embedded.proxy)
    app.router.add_route("*", "/api/{path:.+}", dispatch)
    return app
