"""把已领取轮次使用的附件短暂授权给确切的模型进程域。"""

import asyncio
import base64
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import uuid4

from ghrah.chat.actor import Message
from ghrah.communication.records import DeliveryClaim
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.channel_endpoint import DataEndpoint
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import DownloadSource, ProviderFault, ProviderResult

from .provider_calls import call_provider

TOKEN_BYTES = 32
ACTION = "room_model_attachment"
MOUNT = "/scheme/message/project-room"


@dataclass(frozen=True, slots=True)
class Lease:
    """一个模型步骤可读的消息附件和领取。"""

    domain: str
    claim: DeliveryClaim
    addresses: dict[str, tuple[str, str]]
    transfers: set[asyncio.Task] = field(default_factory=set)


class RoomModelAssets:
    """验证附件调用域、轮次及引用后，交给 Subject 读取原始字节。"""

    def __init__(self, core: Core, caller: KernelClient) -> None:
        self._core, self._caller = core, caller
        self._leases: dict[str, Lease] = {}

    @staticmethod
    def addresses(messages: tuple[Message, ...]) -> dict[str, tuple[str, str]]:
        """计算步骤中的附件地址，无需建立租约。"""
        return {
            block.value: message.room
            for message in messages
            if message.room is not None
            for block in message.blocks
            if block.type != "text"
        }

    @contextmanager
    def lease(
        self, claim: DeliveryClaim | None, domain: str, messages: tuple[Message, ...]
    ) -> Iterator[str | None]:
        """将本步骤中的引用限制在模型调用生存期内。"""
        addresses = self.addresses(messages)
        if not addresses:
            yield None
            return
        if claim is None:
            raise CoreError("STALE_DELIVERY", "当前步骤没有有效领取")
        self._core.messages.require_claim(claim)
        token = uuid4().hex
        lease = self._leases[token] = Lease(domain, claim, addresses)
        try:
            yield token
        finally:
            self._leases.pop(token, None)
            for task in tuple(lease.transfers):
                task.cancel()

    def _authorized(self, domain: str | None, token: str, attachment: str) -> Lease:
        lease = self._leases.get(token)
        if lease is None or lease.domain != domain or attachment not in lease.addresses:
            raise CoreError("ACCESS_DENIED", "当前轮次没有附件读取许可")
        self._core.messages.require_claim(lease.claim)
        return lease

    async def read(self, domain: str | None, arguments: object) -> ProviderResult:
        """只向领取所属进程交付已授权消息引用的指定分块。"""
        if (
            not isinstance(arguments, dict)
            or arguments.keys() != {"token", "attachment_id", "offset"}
            or not isinstance(arguments["token"], str)
            or not isinstance(arguments["attachment_id"], str)
        ):
            raise CoreError("INVALID_ARGUMENT", "附件读取参数无效")
        attachment = arguments["attachment_id"]
        token = arguments["token"]
        lease = self._authorized(domain, token, attachment)
        project, room = lease.addresses[attachment]
        path = f"/scheme/project/default/projects/{project}/rooms/{room}"
        result = await call_provider(
            self._caller,
            path,
            "room_attachment_read",
            {"attachment_id": attachment, "offset": arguments["offset"]},
            timeout_ms=2000,
        )
        self._authorized(domain, token, attachment)
        return ProviderResult(result, "NO_EFFECT")

    async def download(self, domain: str | None, arguments: dict) -> DownloadSource:
        """将同一附件租约接到顺序的数据流，并在轮次结束时取消发送。"""
        if arguments.keys() != {"token", "attachment_id"} or not all(
            isinstance(value, str) for value in arguments.values()
        ):
            raise CoreError("INVALID_ARGUMENT", "附件下载参数无效")
        token, attachment = arguments["token"], arguments["attachment_id"]
        lease = self._authorized(domain, token, attachment)
        first = (await self.read(domain, {**arguments, "offset": 0})).value
        metadata = {key: first[key] for key in ("attachment_id", "size", "filename", "mime")}

        async def send(endpoint: DataEndpoint) -> None:
            task = asyncio.current_task()
            lease.transfers.add(task)
            try:
                block = first
                offset = 0
                while True:
                    self._authorized(domain, token, attachment)
                    if block["offset"] != offset or any(
                        block[key] != value for key, value in metadata.items()
                    ):
                        raise CoreError("PROVIDER_UNAVAILABLE", "附件分块与元数据不一致")
                    data = base64.b64decode(block["data"], validate=True)
                    offset += len(data)
                    next_offset = block["next_offset"]
                    if (
                        not data
                        or offset > metadata["size"]
                        or next_offset != (offset if offset < metadata["size"] else None)
                    ):
                        raise CoreError("PROVIDER_UNAVAILABLE", "附件分块不完整")
                    await endpoint.write(data)
                    if next_offset is None:
                        return
                    block = (await self.read(domain, {**arguments, "offset": offset})).value
            except CoreError as exc:
                raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
            finally:
                lease.transfers.discard(task)

        return DownloadSource(metadata, send)
