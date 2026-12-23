"""把已领取轮次使用的附件短暂授权给确切的模型进程域。"""

import asyncio
import base64
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import uuid4

from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.message_management import MOUNT as MOUNT
from ghrah_kernel.channel_endpoint import DataEndpoint
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import DownloadSource, ProviderFault, ProviderResult

from .provider_calls import call_provider

TOKEN_BYTES = 32
ACTION = "room_model_attachment"
_SUBJECT_READ = "room_attachment_read"
_METADATA_KEYS = ("attachment_id", "size", "filename", "mime")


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
        addresses = {}
        for message in messages:
            for block in message.blocks:
                if block.type == "text":
                    continue
                if message.room is None:
                    raise CoreError("MODEL_ATTACHMENT_UNAVAILABLE", "附件缺少来源 Room")
                if addresses.setdefault(block.value, message.room) != message.room:
                    raise CoreError("ACCESS_DENIED", "同一附件引用不能指向不同的 Room")
        return addresses

    @staticmethod
    def validate(
        claim: DeliveryClaim | None, messages: tuple[Message, ...]
    ) -> dict[str, tuple[str, str]]:
        """预算预检和派发使用同一份 Room 授权范围。"""
        addresses = RoomModelAssets.addresses(messages)
        room = claim.turn.message.room if isinstance(claim, DeliveryClaim) else None
        if room and any(project != room.project_id for project, _ in addresses.values()):
            raise CoreError("ACCESS_DENIED", "当前项目不能读取其他项目的附件")
        return addresses

    @contextmanager
    def lease(
        self, claim: DeliveryClaim | None, domain: str, messages: tuple[Message, ...]
    ) -> Iterator[str | None]:
        """将本步骤中的引用限制在模型调用生存期内。"""
        addresses = self.validate(claim, messages)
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
        result = await self._read(
            domain, arguments["token"], arguments["attachment_id"], offset=arguments["offset"]
        )
        return ProviderResult(result, "NO_EFFECT")

    async def _read(self, domain: str | None, token: str, attachment: str, **options) -> dict:
        lease = self._authorized(domain, token, attachment)
        result = await call_provider(
            self._caller,
            self._room_path(lease, attachment),
            _SUBJECT_READ,
            {"attachment_id": attachment, **options},
            timeout_ms=2000,
        )
        self._authorized(domain, token, attachment)
        return result

    @staticmethod
    def _room_path(lease: Lease, attachment: str) -> str:
        project, room = lease.addresses[attachment]
        return f"/scheme/project/default/projects/{project}/rooms/{room}"

    async def download(self, domain: str | None, arguments: dict) -> DownloadSource:
        """将同一附件租约接到顺序的数据流，并在轮次结束时取消发送。"""
        if arguments.keys() != {"token", "attachment_id"} or not all(
            isinstance(value, str) for value in arguments.values()
        ):
            raise CoreError("INVALID_ARGUMENT", "附件下载参数无效")
        token, attachment = arguments["token"], arguments["attachment_id"]
        lease = self._authorized(domain, token, attachment)
        first = None
        try:
            info = await self._read(domain, token, attachment, metadata_only=True)
        except CoreError as exc:
            if exc.code != "INVALID_ARGUMENT":
                raise
            # 旧 Subject 的 READ 只支持分块，保留其首块用于兼容回退。
            info = first = await self._read(domain, token, attachment, offset=0)
        metadata = {key: info[key] for key in _METADATA_KEYS}
        if (
            metadata["attachment_id"] != attachment
            or type(metadata["size"]) is not int
            or metadata["size"] <= 0
        ):
            raise CoreError("PROVIDER_UNAVAILABLE", "附件元数据无效")

        async def send(endpoint: DataEndpoint) -> None:
            task = asyncio.current_task()
            lease.transfers.add(task)
            try:
                try:
                    await self._send_channel(endpoint, domain, token, attachment, metadata)
                except RemoteError as exc:
                    if exc.code != "NOT_SUPPORTED":
                        raise
                    await self._send_blocks(endpoint, domain, token, attachment, metadata, first)
            except CoreError as exc:
                raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
            finally:
                lease.transfers.discard(task)

        return DownloadSource(metadata, send)

    async def _send_channel(
        self,
        endpoint: DataEndpoint,
        domain: str | None,
        token: str,
        attachment: str,
        metadata: dict,
    ) -> None:
        lease = self._authorized(domain, token, attachment)
        async with self._caller.download(
            self._room_path(lease, attachment), _SUBJECT_READ, {"attachment_id": attachment}
        ) as (source_meta, upstream):
            if source_meta != metadata:
                raise CoreError("PROVIDER_UNAVAILABLE", "附件通道元数据不一致")
            remaining = metadata["size"]
            while True:
                data = await upstream.read(min(65536, remaining + 1))
                self._authorized(domain, token, attachment)
                if not data:
                    if remaining:
                        raise CoreError("PROVIDER_UNAVAILABLE", "附件通道提前关闭")
                    return
                if len(data) > remaining:
                    raise CoreError("PROVIDER_UNAVAILABLE", "附件通道超出声明长度")
                await endpoint.write(data)
                remaining -= len(data)

    async def _send_blocks(
        self,
        endpoint: DataEndpoint,
        domain: str | None,
        token: str,
        attachment: str,
        metadata: dict,
        first: dict | None,
    ) -> None:
        offset = 0
        block = first
        while True:
            if block is None:
                block = await self._read(domain, token, attachment, offset=offset)
            self._authorized(domain, token, attachment)
            if block["offset"] != offset or any(
                block[key] != value for key, value in metadata.items()
            ):
                raise ProviderFault("PROVIDER_UNAVAILABLE", "附件分块与元数据不一致")
            data = base64.b64decode(block["data"], validate=True)
            offset += len(data)
            next_offset = block["next_offset"]
            if (
                not data
                or offset > metadata["size"]
                or next_offset != (offset if offset < metadata["size"] else None)
            ):
                raise ProviderFault("PROVIDER_UNAVAILABLE", "附件分块不完整")
            await endpoint.write(data)
            if next_offset is None:
                return
            block = None
