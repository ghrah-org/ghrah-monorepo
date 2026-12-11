"""为当前模型步骤持有一次性的完整输入快照。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from ghrah.communication.records import DeliveryClaim
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.mapping import MappingWindow


@dataclass(frozen=True, slots=True)
class _Input:
    domain: str
    call_id: str
    claim: DeliveryClaim | None
    payload: bytes


class ProjectModelInputs:
    """一次性许可同时绑定当前模型调用、确切 Worker 和轮次领取。"""

    def __init__(self, core: Core) -> None:
        self._core = core
        self._pending: dict[str, _Input] = {}

    @contextmanager
    def lease(
        self, domain: str, call_id: str, claim: DeliveryClaim | None, payload: bytes
    ) -> Iterator[dict]:
        """在本次调用生存期内允许发布完整输入。"""
        if claim is not None:
            self._core.messages.require_claim(claim)
        token = uuid4().hex
        self._pending[token] = _Input(domain, call_id, claim, payload)
        try:
            yield {"token": token, "length": len(payload)}
        finally:
            self._pending.pop(token, None)

    def publish(
        self, context: ProviderContext, arguments: object, offset: int, target: memoryview
    ) -> MappingWindow:
        """复核调用者和领取，将快照写入本次映射。"""
        if (
            not isinstance(arguments, dict)
            or arguments.keys() != {"token", "call_id"}
            or not isinstance(arguments["token"], str)
            or not isinstance(arguments["call_id"], str)
        ):
            raise CoreError("INVALID_ARGUMENT", "模型输入映射请求无效")
        token = arguments["token"]
        lease = self._pending.get(token)
        if (
            lease is None
            or context.caller_domain_id != lease.domain
            or arguments["call_id"] != lease.call_id
        ):
            raise CoreError("ACCESS_DENIED", "没有本次模型输入的读取许可")
        if lease.claim is not None:
            self._core.messages.require_claim(lease.claim)
        if offset != 0 or len(target) != len(lease.payload):
            raise CoreError("INVALID_ARGUMENT", "应领取完整模型输入")
        target[:] = lease.payload
        del self._pending[token]
        return MappingWindow(len(target))
