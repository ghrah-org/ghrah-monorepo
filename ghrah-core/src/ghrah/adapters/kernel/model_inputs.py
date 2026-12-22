"""把 Kernel 共享映射窗口翻译为一次性模型输入许可的适配器。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from ghrah.entity import CallContext
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.mapping import MappingWindow


@dataclass(slots=True)
class _Input:
    domain: str
    call_id: str
    claim: DeliveryClaim | None
    payload: bytes
    transfer: str | None = None
    offset: int = 0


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
            self._core.messages.require_model_attempt(claim, call_id)
        token = uuid4().hex
        self._pending[token] = _Input(domain, call_id, claim, payload)
        try:
            yield {"token": token, "length": len(payload)}
        finally:
            self._pending.pop(token, None)

    def publish(
        self,
        context: ProviderContext | CallContext,
        arguments: object,
        offset: int,
        target: memoryview,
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
            self._core.messages.require_model_attempt(lease.claim, lease.call_id)
        transfer = context.mapping_transfer
        if transfer is None or (lease.transfer is not None and transfer != lease.transfer):
            raise CoreError("ACCESS_DENIED", "模型输入已绑定另一条窗口序列")
        if offset != lease.offset or offset >= len(lease.payload):
            raise CoreError("INVALID_ARGUMENT", "模型输入窗口偏移无效")
        end = min(len(lease.payload), offset + len(target))
        with memoryview(lease.payload) as payload:
            target[: end - offset] = payload[offset:end]
        lease.transfer, lease.offset = transfer, end
        eof = end == len(lease.payload)
        if eof:
            del self._pending[token]
        return MappingWindow(end - offset, eof, token)
