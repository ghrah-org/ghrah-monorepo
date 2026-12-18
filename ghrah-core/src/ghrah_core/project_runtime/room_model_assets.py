"""把已领取轮次使用的附件短暂授权给确切的模型进程域。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

from ghrah_core.legacy.chat.actor import Message
from ghrah_core.legacy.communication.records import DeliveryClaim
from ghrah_core.legacy.core import Core
from ghrah_core.legacy.errors import CoreError
from ghrah_core.message_management import MOUNT as MOUNT

from .provider_calls import call_provider

TOKEN_BYTES = 32
ACTION = "room_model_attachment"


@dataclass(frozen=True, slots=True)
class Lease:
    """一个模型步骤可读的消息附件和领取。"""

    domain: str
    claim: DeliveryClaim
    addresses: dict[str, tuple[str, str]]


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
        self._leases[token] = Lease(domain, claim, addresses)
        try:
            yield token
        finally:
            self._leases.pop(token, None)

    async def read(self, domain: str | None, arguments: object) -> ProviderResult:
        """只向领取所属进程交付已授权消息引用的指定分块。"""
        if (
            not isinstance(arguments, dict)
            or arguments.keys() != {"token", "attachment_id", "offset"}
            or not isinstance(arguments["token"], str)
            or not isinstance(arguments["attachment_id"], str)
        ):
            raise CoreError("INVALID_ARGUMENT", "附件读取参数无效")
        lease = self._leases.get(arguments["token"])
        attachment = arguments["attachment_id"]
        if lease is None or lease.domain != domain or attachment not in lease.addresses:
            raise CoreError("ACCESS_DENIED", "当前轮次没有附件读取许可")
        self._core.messages.require_claim(lease.claim)
        project, room = lease.addresses[attachment]
        path = f"/scheme/project/default/projects/{project}/rooms/{room}"
        result = await call_provider(
            self._caller,
            path,
            "room_attachment_read",
            {"attachment_id": attachment, "offset": arguments["offset"]},
            timeout_ms=2000,
        )
        self._core.messages.require_claim(lease.claim)
        return ProviderResult(result, "NO_EFFECT")
