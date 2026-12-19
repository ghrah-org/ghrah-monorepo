"""将单文件 multipart 上传逐块交给已注册的组件。"""

import re
from collections.abc import AsyncIterator

from aiohttp import BodyPartReader, MultipartReader, web

from .entity.gateway import CallOutcome, ForwardError, UploadRoute
from .forward import invoke
from .registration import Route
from .registry import Publication, Registry
from .service.upload import transfer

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

    def live() -> bool:
        current = registry.route(request.method, request.path)
        return current is not None and current[0] is publication and current[1] is route

    async def call(action: str, args: dict[str, str], timeout_ms: int) -> CallOutcome:
        return await invoke(registry.caller, handle, action, args, timeout_ms=timeout_ms)

    async def blocks() -> AsyncIterator[bytes]:
        try:
            while block := await part.read_chunk(CHUNK_BYTES):
                yield block
            if await parts.next() is not None:
                raise ForwardError("INVALID_PACKAGE", "NOT_DISPATCHED")
        except (ValueError, web.HTTPBadRequest, OSError) as exc:
            raise ForwardError("INVALID_ARGUMENT", "NOT_DISPATCHED") from exc

    return await transfer(route.action, config, arguments, blocks(), live, call)
