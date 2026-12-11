"""模型工作进程按当前步骤授权读取和编码附件。"""

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable
from contextlib import suppress

from ghrah.chat.actor import Message, ModelError
from ghrah_core.project_runtime.room_model_assets import ACTION, MOUNT
from ghrah_kernel.client import RemoteError
from ghrah_kernel.direct_download import TRANSPORT
from ghrah_kernel.kernel_client import KernelClient

MAX_MODEL_ASSET_BYTES = 12 << 20
MAX_TEXT_FILE_BYTES = 64 << 10
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
ReadBlock = Callable[[str, str, int], Awaitable[dict]]


async def download_asset(caller: KernelClient, token: str, attachment_id: str) -> dict | None:
    """从 Core 获取完整附件。旧内核或旧 Provider 使用既有分块读取。"""
    handle = await caller.open(MOUNT, actions=[ACTION])
    try:
        try:
            receipt = await caller.channel(
                handle,
                direction="download",
                transport=TRANSPORT,
                action=ACTION,
                parameters={"token": token, "attachment_id": attachment_id},
            )
        except RemoteError as exc:
            if exc.code == "NOT_SUPPORTED":
                return None
            raise
        async with await caller.receive_channel(receipt) as endpoint:
            meta = receipt["data_metadata"]
            size = meta.get("size")
            if meta.get("attachment_id") != attachment_id or type(size) is not int or size <= 0:
                raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE")
            if size > MAX_MODEL_ASSET_BYTES:
                raise ModelError("MODEL_INPUT_TOO_LARGE")
            data = bytearray()
            while True:
                async with asyncio.timeout(2.5):
                    block = await endpoint.read(min(65536, size - len(data) + 1))
                if not block:
                    break
                data.extend(block)
                if len(data) > size:
                    raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE")
            if len(data) != size:
                raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE")
            return {**meta, "offset": 0, "data": bytes(data), "next_offset": None}
    finally:
        with suppress(RemoteError, OSError, TimeoutError):
            await caller.close(handle)


async def model_content(
    message: Message, token: str, read: ReadBlock, remaining: int
) -> tuple[list[dict], int]:
    """按块顺序准备图片和文本文件，保持模型请求的字节上限。"""
    content = []
    total = 0
    for block in message.blocks:
        if block.type == "text":
            content.append({"type": "text", "text": block.value})
            continue
        parts = bytearray()
        metadata = None
        while True:
            reply = await read(token, block.value, len(parts))
            if (
                not isinstance(reply, dict)
                or reply.get("attachment_id") != block.value
                or reply.get("offset") != len(parts)
                or type(reply.get("size")) is not int
                or not isinstance(reply.get("filename"), str)
                or not isinstance(reply.get("mime"), str)
                or not isinstance(reply.get("data"), (str, bytes))
            ):
                raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE")
            identity = (reply["size"], reply["filename"], reply["mime"])
            if metadata is not None and metadata != identity:
                raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE")
            metadata = identity
            size, filename, mime = identity
            if size > remaining - total:
                raise ModelError("MODEL_INPUT_TOO_LARGE")
            if block.type == "file" and size > MAX_TEXT_FILE_BYTES:
                raise ModelError("MODEL_FILE_UNSUPPORTED")
            try:
                payload = reply["data"]
                decoded = (
                    base64.b64decode(payload, validate=True)
                    if isinstance(payload, str)
                    else payload
                )
            except (ValueError, binascii.Error) as exc:
                raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE") from exc
            parts.extend(decoded)
            next_offset = reply.get("next_offset")
            if not decoded or len(parts) > size or next_offset not in (None, len(parts)):
                raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE")
            if next_offset is None:
                if len(parts) != size:
                    raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE")
                break
        total += size
        if block.type == "image":
            if mime not in IMAGE_TYPES:
                raise ModelError("MODEL_IMAGE_UNSUPPORTED")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{mime};base64,{base64.b64encode(parts).decode('ascii')}"
                    },
                }
            )
        else:
            try:
                value = parts.decode("utf-8")
            except UnicodeError as exc:
                raise ModelError("MODEL_FILE_UNSUPPORTED") from exc
            if "\0" in value:
                raise ModelError("MODEL_FILE_UNSUPPORTED")
            content.append({"type": "text", "text": f"附件 {filename}\n{value}"})
    return content, total
