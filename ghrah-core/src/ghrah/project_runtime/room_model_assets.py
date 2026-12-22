"""把已领取轮次使用的附件短暂授权给确切的模型进程域。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.message_management import MOUNT as MOUNT
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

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
