"""在原模型调用中向同一 Core 会话发布冻结的结果窗口。"""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from ghrah_core.project_runtime.model_contract import RESULT_LEASE_SECONDS
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.mapping import MappingWindow
from ghrah_kernel.provider import ProviderFault

_Key = tuple[str, str, str | None]


@dataclass(slots=True)
class _Result:
    payload: bytes
    token: str
    version: str
    expiry: asyncio.TimerHandle
    offset: int = 0
    transfer: str | None = None


class ModelResults:
    """按原模型调用与确切接收会话管理结果领取。"""

    def __init__(self) -> None:
        self._pending: dict[_Key, _Result] = {}

    @staticmethod
    def _key(context: ProviderContext, call_id: str) -> _Key:
        return context.session_id, call_id, context.caller_domain_id

    def offer(self, context: ProviderContext, call_id: str, payload: bytes) -> dict:
        """保存已生成的不可变结果，返回有界控制回执。"""
        key = self._key(context, call_id)
        if key in self._pending:
            raise ProviderFault("INVALID_ARGUMENT", "模型结果调用重复", effect="NO_EFFECT")
        loop = asyncio.get_running_loop()
        expiry = loop.call_later(RESULT_LEASE_SECONDS, self._forget, key)
        token, version = uuid4().hex, sha256(payload).hexdigest()
        self._pending[key] = _Result(payload, token, version, expiry)
        return {"result_mapping": {"token": token, "length": len(payload), "version": version}}

    def _forget(self, key: _Key) -> None:
        record = self._pending.pop(key, None)
        if record is not None:
            record.expiry.cancel()

    def release(self, context: ProviderContext, call_id: str) -> None:
        """归还本会话的结果许可。"""
        self._forget(self._key(context, call_id))

    def publish(
        self,
        context: ProviderContext,
        _action: str,
        arguments: object,
        offset: int,
        target: memoryview,
    ) -> MappingWindow:
        """复核领取方和调用，向当前窗口填写已生成的结果字节。"""
        if (
            not isinstance(arguments, dict)
            or arguments.keys() != {"call_id", "token"}
            or not isinstance(arguments["call_id"], str)
            or not isinstance(arguments["token"], str)
        ):
            raise ProviderFault("INVALID_ARGUMENT", "模型结果读取参数无效", effect="NO_EFFECT")
        key = self._key(context, arguments["call_id"])
        result = self._pending.get(key)
        transfer = context.mapping_transfer
        if (
            result is None
            or result.token != arguments["token"]
            or transfer is None
            or (result.transfer is not None and transfer != result.transfer)
        ):
            raise ProviderFault("ACCESS_DENIED", "没有本次模型结果的读取许可", effect="NO_EFFECT")
        if offset != result.offset or offset >= len(result.payload):
            raise ProviderFault("INVALID_ARGUMENT", "模型结果偏移无效", effect="NO_EFFECT")
        end = min(len(result.payload), offset + len(target))
        with memoryview(result.payload) as payload:
            target[: end - offset] = payload[offset:end]
        result.offset, result.transfer = end, transfer
        eof = end == len(result.payload)
        if eof:
            self._forget(key)
        return MappingWindow(end - offset, eof, result.version)
