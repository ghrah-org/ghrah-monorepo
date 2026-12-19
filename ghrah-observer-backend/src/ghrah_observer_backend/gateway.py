# SPDX-License-Identifier: Apache-2.0
"""转发已发布的业务操作，读取请求后再次检查原路由资格。"""

import json

from aiohttp import web

from .entity.gateway import ForwardError
from .forward import invoke
from .http_errors import error, failure
from .registry import Registry
from .uploads import upload


def _encode(value: object) -> str:
    return json.dumps(value, allow_nan=False)


async def _arguments(request: web.Request, limit: int) -> dict[str, object] | web.Response:
    try:
        body = await request.clone(client_max_size=limit).read()
    except web.HTTPRequestEntityTooLarge:
        return error("INVALID_ARGUMENT", 413)
    if not body:
        return {}
    if request.content_type != "application/json":
        return error("INVALID_ARGUMENT", 415)
    try:
        arguments = json.loads(body.decode("utf-8"))
        if not isinstance(arguments, dict):
            return error("INVALID_ARGUMENT", 400)
        json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except ValueError, RecursionError:
        return error("INVALID_ARGUMENT", 400)
    return arguments


async def dispatch(registry: Registry, request: web.Request) -> web.Response:
    """调用仍有效的发布句柄，结束时归还在途引用。"""
    match = registry.route(request.method, request.path)
    if match is None:
        return error("ROUTE_UNAVAILABLE", 404)
    publication, route = match
    arguments = {}
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin and origin != f"{request.scheme}://{request.host}":
            return error("INVALID_ORIGIN", 403)
        if route.upload is None:
            parsed = await _arguments(request, route.request_body_bytes)
            if isinstance(parsed, web.Response):
                return parsed
            arguments = parsed
    current = registry.route(request.method, request.path)
    if current is None or current[0] is not publication or current[1] is not route:
        return error("ROUTE_UNAVAILABLE", 404)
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
        try:
            return web.json_response(result.value, dumps=_encode)
        except ValueError, TypeError, RecursionError:
            return failure(ForwardError("PROTOCOL_ERROR", result.effect))
    except ForwardError as exc:
        return failure(exc)
    finally:
        publication.release()
