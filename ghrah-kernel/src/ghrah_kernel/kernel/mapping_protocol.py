# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Shared Mapping v1 的操作分派与连续窗口状态。"""

import asyncio
from dataclasses import dataclass

from ..mapping_contract import (
    MAPPING_VERSION,
    OPERATIONS,
    SHARED_MAPPING,
    local_backend,
    validate_offer,
)
from .mapping_policy import Admission
from .rpc_results import Frozen
from .tables import KernelFault


@dataclass(slots=True)
class Transfer:
    identifier: str
    admission: Admission
    session: str
    handle: str
    action: str
    capacity: int
    payload: bytes | None
    offset: int
    version: str | None
    expires: float
    key: tuple[str, int] | None = None
    receipt: tuple[int, bool, str] | None = None
    frozen: Frozen | None = None


class MappingProtocol:
    def __init__(self, mappings):
        self.mappings = mappings
        self.transfers: dict[str, Transfer] = {}

    async def dispatch(self, session, request):
        meta = request.meta
        operation = meta.get("operation")
        fields = OPERATIONS.get(operation) if isinstance(operation, str) else None
        if operation == "rpc_reserve":
            fields = (
                {"handle", "action", "length", "deadline", "sha256", "admission_generation"},
                {"sync_parent"},
            )
        if operation in ("rpc_commit", "rpc_query"):
            fields = ({"invocation", "reference"}, set())
        if operation == "rpc_result":
            fields = ({"invocation", "reference", "deadline"}, set())
        base = {"op", "operation", "protocol_version"}
        if fields is None or not base <= meta.keys() or type(meta["protocol_version"]) is not int:
            raise KernelFault("INVALID_ARGUMENT", "共享映射操作或版本字段无效")
        required, optional = fields
        if not (base | required) <= meta.keys() <= (base | required | optional):
            raise KernelFault("INVALID_ARGUMENT", "共享映射操作参数不匹配")
        selection = session.hello.get("shared_mapping")
        version = meta["protocol_version"]
        if operation in ("policy_status", "policy_configure"):
            if version != MAPPING_VERSION:
                raise KernelFault("NOT_SUPPORTED", "不支持此映射策略版本")
            if request.opaque_payload is not None:
                raise KernelFault("INVALID_ARGUMENT", "映射策略不接收正文")
            policy = self.mappings.policy
            policy.authorize(session, meta["admin_cap"])
            if operation == "policy_status":
                return policy.status()
            if "drain_timeout_ms" in meta and type(meta["drain_timeout_ms"]) is not int:
                raise KernelFault("INVALID_ARGUMENT", "映射排空预算必须为整数")
            return policy.configure(meta["mode"], meta.get("drain_timeout_ms"))
        if selection is None or selection["version"] != version:
            raise KernelFault("NOT_SUPPORTED", "会话未协商此共享映射扩展版本")
        if operation == "create":
            if meta["mapping_mode"] not in selection["modes"]:
                raise KernelFault("NOT_SUPPORTED", "会话未协商此映射类型")
            if meta["mapping_mode"] == "window":
                return await self.start(session, request)
            return await self.mappings.create(session, request, protocol_version=version)
        if request.opaque_payload is not None:
            raise KernelFault("INVALID_ARGUMENT", "映射控制操作不接收正文")
        if operation == "rpc_reserve":
            return await self.mappings.kernel.calls.requests.reserve(session, request)
        if operation in ("rpc_commit", "rpc_query"):
            return await self.mappings.kernel.calls.requests.commit(session, meta)
        if operation == "rpc_result":
            if not isinstance(meta["invocation"], str):
                raise KernelFault("INVALID_ARGUMENT", "调用标识无效")
            frozen = self.mappings.kernel.calls.results.resolve(session, meta["invocation"])
            if meta["reference"] != frozen.ref["reference"]:
                raise KernelFault("STALE_REFERENCE", "结果版本不匹配")
            return await self.start(session, request, frozen)
        if operation in ("next", "close_transfer"):
            return await self.advance(session, request)
        if operation == "query":
            return self.mappings.settlement.query(session.session_id, meta["reference"])
        field = {
            "cancel": ("cancel_mapping", "request_id"),
            "confirm": ("claim_mapping", "reference"),
            "release": ("release_mapping", "reference"),
        }[operation]
        return self.mappings.disposition(session, {field[0]: meta[field[1]]})

    async def start(self, session, request, frozen=None):
        admission = self.mappings.policy.start()
        self.prune()
        if len(self.transfers) >= self.mappings.budget.waiters:
            raise KernelFault("MAPPING_QUOTA_EXCEEDED", "连续传输名额已满")
        identifier = f"{admission.identifier}:{self.mappings.kernel.new_id('mapping-transfer')}"
        meta = request.meta
        if frozen is not None:
            meta = {
                "handle": frozen.invocation.source,
                "action": frozen.invocation.action,
                "capacity": self.mappings.budget.window,
                "version": frozen.ref["reference"],
            }
        transfer = Transfer(
            identifier,
            admission,
            session.session_id,
            meta["handle"],
            meta["action"],
            meta["capacity"],
            request.opaque_payload,
            meta.get("offset", 0),
            meta.get("version"),
            expires=0,
            frozen=frozen,
        )
        self.transfers[identifier] = transfer
        return await self.window(session, request, transfer)

    async def advance(self, session, request):
        identifier = request.meta["transfer"]
        if not isinstance(identifier, str):
            raise KernelFault("INVALID_ARGUMENT", "映射传输标识无效")
        self.mappings.policy.refresh()
        self.prune()
        transfer = self.transfers.get(identifier)
        if transfer is None:
            if request.meta["operation"] == "close_transfer":
                return {"closed": False}
            raise KernelFault("STALE_REFERENCE", "连续传输已结束")
        if transfer.session != session.session_id:
            raise KernelFault("ACCESS_DENIED", "映射传输不属于本会话")
        if request.meta["operation"] == "close_transfer":
            self.transfers.pop(identifier)
            if transfer.key is not None:
                self.mappings.cancel(transfer.key)
            return {"closed": True}
        if transfer.frozen is None:
            self.mappings.kernel._target(session, transfer.handle)
        else:
            transfer.frozen.check(self.mappings.kernel, session)
        if transfer.key is not None:
            raise KernelFault("MAPPING_WINDOW_BUSY", "本传输的上一窗尚未结算")
        return await self.window(session, request, transfer)

    async def window(self, session, request, transfer):
        transfer.key = (session.session_id, request.req_id)
        transfer.expires = 0
        meta = {
            **request.meta,
            "handle": transfer.handle,
            "action": transfer.action,
            "capacity": transfer.capacity,
            "offset": transfer.offset,
            "version": transfer.version,
            "mapping_mode": "window",
            "mapping_transfer": transfer.identifier,
        }
        if transfer.frozen is not None:
            meta["capacity"] = min(
                transfer.capacity, transfer.frozen.ref["length"] - transfer.offset
            )
        try:
            return await self.mappings.create(
                session,
                request,
                protocol_version=request.meta["protocol_version"],
                admission=transfer.admission,
                mapping_meta=meta,
                mapping_payload=transfer.payload,
                frozen=transfer.frozen,
            )
        except BaseException:
            self.transfers.pop(transfer.identifier, None)
            raise

    def issued(self, identifier, length, eof, version):
        self.transfers[identifier].receipt = (length, eof, version)

    def settled(self, identifier, delivered, returned):
        transfer = self.transfers.get(identifier)
        if transfer is None:
            return
        session = self.mappings.kernel.sessions.get(transfer.session)
        if not delivered or session is None or not session.active or transfer.receipt is None:
            self.transfers.pop(identifier)
            return
        transfer.expires = asyncio.get_running_loop().time() + 60
        if not returned:
            return
        if transfer.receipt[1]:
            self.transfers.pop(identifier)
            return
        length, _, transfer.version = transfer.receipt
        transfer.offset += length
        transfer.key = None
        transfer.receipt = None

    def prune(self):
        now = asyncio.get_running_loop().time()
        for identifier, transfer in list(self.transfers.items()):
            session = self.mappings.kernel.sessions.get(transfer.session)
            if (
                session is None
                or not session.active
                or (transfer.expires and transfer.expires <= now)
            ):
                self.transfers.pop(identifier)


def reader_capabilities(mappings, session, offered: object) -> dict:
    """仅向有兼容宿主后端的受管读端提供窗口协商。"""
    if offered is ...:
        return mappings.capabilities(session)
    try:
        offer = validate_offer(offered, "reader")
    except ValueError as exc:
        raise KernelFault("INVALID_ARGUMENT", str(exc)) from exc
    backend = local_backend()
    if not (
        mappings.shared_enabled
        and mappings.policy.state == "enabled"
        and backend == "linux-memfd"
        and session.domain_id is not None
        and MAPPING_VERSION in offer["versions"]
        and backend in offer["backends"]
    ):
        return mappings.capabilities(session)
    budget = mappings.budget
    return {
        SHARED_MAPPING: {
            "role": "reader",
            "version": MAPPING_VERSION,
            "admission_generation": mappings.policy.start().identifier,
            "backend": backend,
            "modes": ["snapshot", "window"],
            "window_bytes": budget.window,
            "snapshot_max_bytes": budget.snapshot,
            "global_inflight_bytes": budget.bytes,
            "session_inflight_bytes": budget.session_bytes,
            "producer_inflight_bytes": budget.producer_bytes,
            "receiver_inflight_bytes": budget.receiver_bytes,
            "global_objects": budget.objects,
            "session_objects": budget.session_objects,
            "domain_objects": budget.domain_objects,
            "max_waiters": budget.waiters,
            "max_transfers": budget.waiters,
            "establish_timeout_ms": budget.establish_ms,
        }
    }
