"""将单文件 multipart 上传逐块交给已注册的组件。"""

import base64
import re
from contextlib import suppress

from aiohttp import BodyPartReader, MultipartReader, web

from .entity.gateway import CallOutcome, ForwardError
from .forward import invoke
from .registration import Route, UploadRoute
from .registry import Publication, Registry

CHUNK_BYTES = 32 << 10


async def _read_file(
    request: web.Request, config: UploadRoute
) -> tuple[MultipartReader, BodyPartReader, dict[str, str]]:
    """先校验请求和单文件元数据，再允许创建组件上传会话。"""
    if request.content_type != "multipart/form-data":
        raise ForwardError("UNSUPPORTED_ARCHIVE", "NOT_DISPATCHED")
    if request.content_length is not None and request.content_length > config.max_bytes + 8192:
        raise ForwardError("TOO_LARGE", "NOT_DISPATCHED")
    try:
        parts = await request.multipart()
        part = await parts.next()
    except (ValueError, web.HTTPBadRequest) as exc:
        raise ForwardError("INVALID_ARGUMENT", "NOT_DISPATCHED") from exc
    if not isinstance(part, BodyPartReader) or part.name != "file" or not part.filename:
        raise ForwardError("INVALID_ARGUMENT", "NOT_DISPATCHED")

    arguments = {"filename": part.filename}
    if config.requires_upload_token:
        tokens = request.query.getall("upload_token", [])
        if len(tokens) != 1 or not re.fullmatch(r"[0-9a-f]{32}", tokens[0]):
            raise ForwardError("INVALID_ARGUMENT", "NOT_DISPATCHED")
        arguments["upload_token"] = tokens[0]
    return parts, part, arguments


async def upload(
    request: web.Request, registry: Registry, publication: Publication, route: Route
) -> CallOutcome:
    """转交文件名、块与提交动作，上传失败时取消会话。"""
    config, handle = route.upload, publication.handle
    assert config is not None and handle is not None
    parts, part, arguments = await _read_file(request, config)

    def ensure_live() -> None:
        current = registry.route(request.method, request.path)
        if current is None or current[0] is not publication or current[1] is not route:
            raise ForwardError("ROUTE_UNAVAILABLE")

    ensure_live()
    start = await invoke(registry.caller, handle, route.action, arguments)
    receipt = start.value
    if not isinstance(receipt, dict) or not isinstance(receipt.get("upload_id"), str):
        raise ForwardError("PROVIDER_UNAVAILABLE", start.effect)
    args = {"upload_id": receipt["upload_id"]}
    total = 0
    complete = False
    try:
        while block := await part.read_chunk(CHUNK_BYTES):
            total += len(block)
            if total > config.max_bytes:
                raise ForwardError("TOO_LARGE")
            ensure_live()
            await invoke(
                registry.caller,
                handle,
                config.append,
                {
                    **args,
                    "data": base64.b64encode(block).decode("ascii"),
                },
            )
        if total == 0 or await parts.next() is not None:
            raise ForwardError("INVALID_PACKAGE")
        ensure_live()
        result = await invoke(registry.caller, handle, config.finish, args, timeout_ms=300_000)
        complete = True
        return result
    except (ValueError, web.HTTPBadRequest) as exc:
        raise ForwardError("INVALID_ARGUMENT") from exc
    finally:
        if not complete:
            with suppress(ForwardError, ConnectionError, OSError):
                await invoke(registry.caller, handle, config.abort, args)
