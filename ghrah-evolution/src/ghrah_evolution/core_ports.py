"""经 Kernel 调用 Core 能力权威接口的证据、基线、暂存与发布适配器。"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import re
from typing import Any, Protocol

from ghrah_kernel.client import RemoteError

from .authority_tree import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TREE_BYTES,
    encode_tree,
    sha256_digest,
    valid_binding_path,
)
from .ports import (
    BaselineSnapshot,
    EvidencePage,
    PortUnavailable,
    PromotionResult,
    StagedCandidate,
    StageRequest,
)

_TRANSIENT_CODES = frozenset(
    ("PROVIDER_UNAVAILABLE", "SERVICE_UNAVAILABLE", "HANDLE_NOT_FOUND", "BUSY", "WAIT_TIMEOUT")
)
_ARCHIVE_FORMAT = "ghrah-tree+gzip/v1"
_MAX_CHUNK = 65536
_SNAPSHOT_PAGE_BYTES = 1048576
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_HEX64 = re.compile(r"[0-9a-f]{64}")


class BoundCaller(Protocol):
    """Kernel Caller 中打开、调用、关闭受授权句柄的最小接口。"""

    async def open_receipt(self, path: str, *, actions: list[str] | None = None) -> dict[str, Any]:
        """打开资源并返回句柄与实例证据。"""
        ...

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        """在句柄上执行一次同步动作。"""
        ...

    async def close(self, handle: str) -> Any:
        """释放本次调用打开的句柄。"""
        ...


def _protocol(message: str) -> PortUnavailable:
    """构造不可重试的协议错误，避免将畸形回执当成临时故障。"""
    return PortUnavailable("AUTHORITY_PROTOCOL_INVALID", message, retryable=False)


class KernelCoreBinding:
    """经稳定 Core 资源路径调用权威动作，不直读其他模块的数据库或文件。"""

    def __init__(self, caller: BoundCaller | None, *, path: str):
        """校验 Kernel Caller 与绑定路径；缺失时显式拒绝装配。"""
        if caller is None:
            raise ValueError("core_binding 需要可用的 Kernel Caller")
        if not valid_binding_path(path):
            raise ValueError("core_binding 必须是以 / 开头的 Kernel 资源路径")
        self._caller = caller
        self._path = path

    async def _invoke(self, action: str, arguments: dict[str, Any]) -> Any:
        """打开单动作授权句柄并调用一次，异常统一映射为端口状态。"""
        try:
            receipt = await self._caller.open_receipt(self._path, actions=[action])
            handle = receipt.get("handle_id") if isinstance(receipt, dict) else None
            if not isinstance(handle, str) or not handle:
                raise PortUnavailable("AUTHORITY_UNAVAILABLE", "Core 绑定未返回有效句柄")
            try:
                return await self._caller.call(handle, action, arguments)
            finally:
                await self._caller.close(handle)
        except RemoteError as exc:
            raise PortUnavailable(
                exc.code, str(exc), retryable=exc.code in _TRANSIENT_CODES
            ) from exc
        except PortUnavailable:
            raise
        except (TimeoutError, ConnectionError, OSError) as exc:
            raise PortUnavailable(
                "AUTHORITY_UNAVAILABLE", "Core 能力权威调用暂不可达", retryable=True
            ) from exc

    async def read(self, source: dict[str, Any], *, cursor: str | None, limit: int) -> EvidencePage:
        """按固定来源分页读取 Core 规范证据。"""
        arguments: dict[str, Any] = {"source": source, "limit": limit}
        if cursor is not None:
            arguments["cursor"] = cursor
        view = await self._invoke("agent_evidence_read", arguments)
        if not isinstance(view, dict):
            raise _protocol("Core 证据回执不是对象")
        items = view.get("items")
        omitted = view.get("omitted_count", 0)
        complete = view.get("complete")
        next_cursor = view.get("next_cursor")
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise _protocol("Core 证据条目不是对象列表")
        if isinstance(omitted, bool) or not isinstance(omitted, int) or omitted < 0:
            raise _protocol("Core 证据省略计数无效")
        if not isinstance(complete, bool):
            raise _protocol("Core 证据完成标志无效")
        if complete and next_cursor is not None:
            raise _protocol("Core 证据已完成却仍返回游标")
        if not complete and (not isinstance(next_cursor, str) or not next_cursor):
            raise _protocol("Core 证据未完成却缺少游标")
        return EvidencePage(tuple(items), next_cursor, complete, omitted)

    async def _read_tree(self, version_id: str, digest: str) -> dict[str, bytes]:
        """打开固定摘要的已发布版本并分页读取、核验完整目录树。"""
        ref = {"kind": "ability_version", "id": version_id, "expected_digest": digest}
        subject = {"kind": "ability_version", "id": version_id, "digest": digest}
        opened = await self._invoke("ability_snapshot_open", {"ref": ref})
        if not isinstance(opened, dict):
            raise _protocol("Core 快照回执不是对象")
        snapshot_id = opened.get("snapshot_id")
        metadata = opened.get("entries")
        if (
            not isinstance(snapshot_id, str)
            or not snapshot_id
            or opened.get("subject") != subject
            or not isinstance(metadata, list)
        ):
            raise _protocol("Core 快照回执缺少有效身份或目录")
        files: dict[str, bytes] = {}
        seen: set[str] = set()
        cursor: str | None = None
        total = 0
        while True:
            arguments: dict[str, Any] = {
                "snapshot_id": snapshot_id,
                "max_bytes": _SNAPSHOT_PAGE_BYTES,
            }
            if cursor is not None:
                arguments["cursor"] = cursor
            page = await self._invoke("ability_snapshot_read", arguments)
            if not isinstance(page, dict) or page.get("subject") != subject:
                raise _protocol("Core 快照页身份与基线不一致")
            entries = page.get("entries")
            if not isinstance(entries, list):
                raise _protocol("Core 快照页缺少条目列表")
            for entry in entries:
                if not isinstance(entry, dict):
                    raise _protocol("Core 快照条目不是对象")
                path, expected = entry.get("path"), entry.get("sha256")
                size, encoded = entry.get("size"), entry.get("data_base64")
                if (
                    not isinstance(path, str)
                    or not path
                    or path.startswith("/")
                    or "\\" in path
                    or "\x00" in path
                    or any(part in ("", ".", "..") for part in path.split("/"))
                    or path in files
                    or not isinstance(expected, str)
                    or _DIGEST.fullmatch(expected) is None
                    or isinstance(size, bool)
                    or not isinstance(size, int)
                    or size < 0
                    or not isinstance(encoded, str)
                ):
                    raise _protocol("Core 快照条目路径、大小或摘要字段无效")
                try:
                    data = base64.b64decode(encoded.encode("ascii"), validate=True)
                except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                    raise _protocol("Core 快照条目不是有效 base64") from exc
                if (
                    len(data) != size
                    or len(data) > MAX_FILE_BYTES
                    or sha256_digest(data) != expected
                ):
                    raise _protocol("Core 快照条目字节与摘要不符")
                total += size
                if total > MAX_TREE_BYTES or len(files) >= MAX_FILES:
                    raise PortUnavailable(
                        "ARCHIVE_TOO_LARGE", "Core 快照目录树超出大小上限", retryable=False
                    )
                files[path] = data
            complete, next_cursor = page.get("complete"), page.get("next_cursor")
            if not isinstance(complete, bool):
                raise _protocol("Core 快照页完成标志无效")
            if complete:
                if next_cursor is not None:
                    raise _protocol("Core 快照页已完成却仍返回游标")
                return files
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen:
                raise _protocol("Core 快照分页游标缺失或未推进")
            seen.add(next_cursor)
            cursor = next_cursor

    async def read_baseline(self, *, version_id: str, digest: str, member: str) -> BaselineSnapshot:
        """读取已发布版本快照中目标成员的精确字节。"""
        files = await self._read_tree(version_id, digest)
        if member not in files:
            raise PortUnavailable(
                "BASELINE_MEMBER_MISSING", "基线快照中不存在目标成员", retryable=False
            )
        return BaselineSnapshot(version_id, digest, member, files[member])

    async def stage(self, request: StageRequest) -> StagedCandidate:
        """以基线快照替换目标成员，分块提交候选归档并核对暂存身份。"""
        if (
            not isinstance(request.original, bytes)
            or not isinstance(request.patched, bytes)
            or _HEX64.fullmatch(request.patched_sha256) is None
            or hashlib.sha256(request.patched).hexdigest() != request.patched_sha256
        ):
            raise PortUnavailable(
                "STAGE_REQUEST_INVALID", "候选补丁字节或摘要与请求不一致", retryable=False
            )
        files = await self._read_tree(request.baseline_version_id, request.baseline_digest)
        if files.get(request.target_member) != request.original:
            raise PortUnavailable(
                "BASELINE_MISMATCH", "Core 基线成员字节与物化原稿不一致", retryable=False
            )
        patched = dict(files)
        patched[request.target_member] = request.patched
        try:
            archive = await asyncio.to_thread(encode_tree, patched)
        except ValueError as exc:
            raise PortUnavailable("ARCHIVE_TOO_LARGE", str(exc), retryable=False) from exc
        begin = await self._invoke(
            "ability_candidate_begin",
            {
                "request_key": request.request_key,
                "baseline": {
                    "kind": "ability_version",
                    "id": request.baseline_version_id,
                    "digest": request.baseline_digest,
                },
                "origin": {
                    "module": "ghrah-evolution",
                    "run_id": request.run_id,
                    "candidate_id": request.candidate_id,
                },
                "upload": {"format": _ARCHIVE_FORMAT, "max_chunk_bytes": _MAX_CHUNK},
            },
        )
        if not isinstance(begin, dict):
            raise _protocol("Core 候选上传回执不是对象")
        status, upload_id = begin.get("status"), begin.get("upload_id")
        if status == "completed":
            existing = begin.get("candidate_id")
            if not isinstance(existing, str) or not existing:
                raise _protocol("Core 已完成上传缺少候选标识")
            candidate = await self._invoke("ability_candidate_get", {"candidate_id": existing})
            return self._staged(candidate, request)
        if status != "open" or not isinstance(upload_id, str) or not upload_id:
            raise _protocol("Core 候选上传回执状态或标识无效")
        offset, chunk_size = begin.get("next_offset"), begin.get("max_chunk_bytes")
        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or offset > len(archive)
            or isinstance(chunk_size, bool)
            or not isinstance(chunk_size, int)
            or not 1 <= chunk_size <= _MAX_CHUNK
        ):
            raise _protocol("Core 候选上传回执偏移或块预算无效")
        while offset < len(archive):
            chunk = archive[offset : offset + chunk_size]
            progress = await self._invoke(
                "ability_candidate_append",
                {
                    "upload_id": upload_id,
                    "offset": offset,
                    "data_base64": base64.b64encode(chunk).decode("ascii"),
                    "chunk_sha256": sha256_digest(chunk),
                },
            )
            if (
                not isinstance(progress, dict)
                or progress.get("status") != "open"
                or progress.get("upload_id") != upload_id
                or progress.get("next_offset") != offset + len(chunk)
            ):
                raise _protocol("Core 候选分块回执未确认预期偏移")
            offset += len(chunk)
        candidate = await self._invoke(
            "ability_candidate_finish",
            {
                "upload_id": upload_id,
                "total_bytes": len(archive),
                "archive_sha256": sha256_digest(archive),
            },
        )
        return self._staged(candidate, request)

    @staticmethod
    def _staged(view: Any, request: StageRequest) -> StagedCandidate:
        """核验候选属于本次请求的基线、来源与唯一目标成员。"""
        if not isinstance(view, dict):
            raise _protocol("Core 候选回执不是对象")
        candidate_id, digest, state = (
            view.get("candidate_id"),
            view.get("digest"),
            view.get("state"),
        )
        changed, baseline, origin = (
            view.get("changed_paths"),
            view.get("baseline"),
            view.get("origin"),
        )
        expected_baseline = {
            "kind": "ability_version",
            "id": request.baseline_version_id,
            "digest": request.baseline_digest,
        }
        expected_origin = {
            "module": "ghrah-evolution",
            "run_id": request.run_id,
            "candidate_id": request.candidate_id,
        }
        if (
            not isinstance(candidate_id, str)
            or not candidate_id
            or not isinstance(digest, str)
            or _DIGEST.fullmatch(digest) is None
            or state != "staged"
            or changed != [request.target_member]
            or baseline != expected_baseline
            or origin != expected_origin
        ):
            raise _protocol("Core 候选身份、基线、来源或变更路径不符合请求")
        return StagedCandidate(
            candidate_id=candidate_id,
            digest=digest,
            changed_paths=(request.target_member,),
            baseline_version_id=request.baseline_version_id,
            baseline_digest=request.baseline_digest,
        )

    async def promote(
        self, *, candidate_id: str, expected_digest: str, idempotency_key: str
    ) -> PromotionResult:
        """请求 Core 将候选原子发布为不可变版本并归一结果。"""
        view = await self._invoke(
            "ability_promote",
            {
                "candidate_id": candidate_id,
                "expected_digest": expected_digest,
                "idempotency_key": idempotency_key,
            },
        )
        return self._promotion(view)

    async def get_promotion(self, *, idempotency_key: str) -> PromotionResult:
        """按稳定幂等键查询发布；尚无记录视为仍在发送中。"""
        try:
            view = await self._invoke("ability_promotion_get", {"idempotency_key": idempotency_key})
        except PortUnavailable as exc:
            if exc.code == "NOT_FOUND":
                return PromotionResult(status="pending")
            raise
        return self._promotion(view)

    @staticmethod
    def _promotion(view: Any) -> PromotionResult:
        """校验 Core 发布回执并映射为发布驱动结果。"""
        if not isinstance(view, dict):
            raise _protocol("Core 发布回执不是对象")
        status = view.get("status")
        promotion = view.get("promotion_id")
        promotion = promotion if isinstance(promotion, str) and promotion else None
        if status == "published":
            version, label = view.get("version_id"), view.get("version_label")
            if (
                not isinstance(version, str)
                or not version
                or (label is not None and not isinstance(label, str))
            ):
                raise _protocol("Core 发布回执缺少有效版本身份")
            return PromotionResult(
                status="published", promotion_id=promotion, version_id=version, version_label=label
            )
        if status == "pending":
            return PromotionResult(status="pending", promotion_id=promotion)
        if status == "failed":
            code, message = view.get("error_code"), view.get("error_message")
            return PromotionResult(
                status="failed",
                promotion_id=promotion,
                error_code=code if isinstance(code, str) and code else "PROMOTE_REJECTED",
                error_message=message if isinstance(message, str) and message else "Core 拒绝发布",
                retryable=bool(view.get("retryable", False)),
            )
        raise _protocol("Core 发布回执包含未知状态")
