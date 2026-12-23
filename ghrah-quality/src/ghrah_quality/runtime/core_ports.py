"""经 Kernel 授权读取 Core 能力权威只读快照的质检适配器。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Any, Protocol

from ghrah_kernel.client import RemoteError

from ..domain.models import SnapshotEntry, SnapshotView, SubjectRef
from ..ports import SnapshotError, SnapshotReader

_TRANSIENT = frozenset(
    (
        "PROVIDER_UNAVAILABLE",
        "SERVICE_UNAVAILABLE",
        "HANDLE_NOT_FOUND",
        "BUSY",
        "WAIT_TIMEOUT",
        "SNAPSHOT_UNAVAILABLE",
    )
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_PAGE_BYTES = 1048576
_MAX_FILES = 256
_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_TOTAL_BYTES = 32 * 1024 * 1024


def _valid_path(path: object) -> bool:
    """校验 Kernel 资源路径不含空白或控制字符，避免绑定到错误资源。"""
    return (
        isinstance(path, str)
        and 1 <= len(path) <= 512
        and path.startswith("/")
        and all(char.isprintable() and not char.isspace() for char in path)
    )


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


def _invalid(message: str) -> SnapshotError:
    """构造不可重试的快照协议错误。"""
    return SnapshotError("SNAPSHOT_PROTOCOL_INVALID", message, retryable=False)


class KernelSnapshotReader(SnapshotReader):
    """把质检的同步只读端口映射到 Core 快照动作，不读取其他模块数据库。"""

    def __init__(self, caller: BoundCaller | None, *, path: str):
        """校验 Kernel Caller 与 Core 能力方案路径。"""
        if caller is None:
            raise ValueError("core_binding 需要可用的 Kernel Caller")
        if not _valid_path(path):
            raise ValueError("core_binding 必须是以 / 开头的 Kernel 资源路径")
        self._caller = caller
        self._path = path

    async def _invoke(self, action: str, arguments: dict[str, Any]) -> Any:
        """打开单动作授权句柄并调用一次，归一化远程异常。"""
        try:
            receipt = await self._caller.open_receipt(self._path, actions=[action])
            handle = receipt.get("handle_id") if isinstance(receipt, dict) else None
            if not isinstance(handle, str) or not handle:
                raise SnapshotError(
                    "DEPENDENCY_UNAVAILABLE", "Core 绑定未返回有效句柄", retryable=True
                )
            try:
                return await self._caller.call(handle, action, arguments)
            finally:
                await self._caller.close(handle)
        except RemoteError as exc:
            raise SnapshotError(exc.code, str(exc), retryable=exc.code in _TRANSIENT) from exc
        except SnapshotError:
            raise
        except (TimeoutError, ConnectionError, OSError) as exc:
            raise SnapshotError(
                "DEPENDENCY_UNAVAILABLE", "Core 只读快照暂不可达", retryable=True
            ) from exc

    async def open(self, subject: SubjectRef) -> SnapshotView:
        """按固定引用分页读取完整快照并逐项核验身份、摘要和大小。"""
        expected_subject = subject.to_dict()
        ref = {
            "kind": subject.kind,
            "id": subject.id,
            "expected_digest": subject.digest,
        }
        opened = await self._invoke("ability_snapshot_open", {"ref": ref})
        if not isinstance(opened, dict):
            raise _invalid("Core 快照回执不是对象")
        snapshot_id, entries = opened.get("snapshot_id"), opened.get("entries")
        if (
            not isinstance(snapshot_id, str)
            or not snapshot_id
            or opened.get("subject") != expected_subject
            or not isinstance(entries, list)
        ):
            raise _invalid("Core 快照身份、摘要或目录元数据与请求不一致")
        files: list[SnapshotEntry] = []
        paths: set[str] = set()
        total = 0
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            arguments: dict[str, Any] = {"snapshot_id": snapshot_id, "max_bytes": _PAGE_BYTES}
            if cursor is not None:
                arguments["cursor"] = cursor
            page = await self._invoke("ability_snapshot_read", arguments)
            if not isinstance(page, dict) or page.get("subject") != expected_subject:
                raise _invalid("Core 快照页身份与请求不一致")
            page_entries = page.get("entries")
            if not isinstance(page_entries, list):
                raise _invalid("Core 快照页缺少条目列表")
            for entry in page_entries:
                if not isinstance(entry, dict):
                    raise _invalid("Core 快照条目不是对象")
                path, expected = entry.get("path"), entry.get("sha256")
                size, encoded = entry.get("size"), entry.get("data_base64")
                if (
                    not isinstance(path, str)
                    or not path
                    or path.startswith("/")
                    or "\\" in path
                    or "\x00" in path
                    or any(part in ("", ".", "..") for part in path.split("/"))
                    or path in paths
                    or not isinstance(expected, str)
                    or _DIGEST.fullmatch(expected) is None
                    or isinstance(size, bool)
                    or not isinstance(size, int)
                    or size < 0
                    or not isinstance(encoded, str)
                ):
                    raise _invalid("Core 快照条目的路径、大小或摘要无效")
                try:
                    data = base64.b64decode(encoded.encode("ascii"), validate=True)
                except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                    raise _invalid("Core 快照条目不是有效 base64") from exc
                if (
                    len(data) != size
                    or len(data) > _MAX_FILE_BYTES
                    or "sha256:" + hashlib.sha256(data).hexdigest() != expected
                ):
                    raise _invalid("Core 快照条目字节与摘要或大小不符")
                total += size
                if total > _MAX_TOTAL_BYTES or len(files) >= _MAX_FILES:
                    raise _invalid("Core 快照目录树超出质检读取上限")
                paths.add(path)
                files.append(SnapshotEntry(path, expected.removeprefix("sha256:"), data))
            complete, next_cursor = page.get("complete"), page.get("next_cursor")
            if not isinstance(complete, bool):
                raise _invalid("Core 快照页完成标志无效")
            if complete:
                if next_cursor is not None:
                    raise _invalid("Core 快照页已完成却仍返回游标")
                return SnapshotView(subject, subject.digest, tuple(files))
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen:
                raise _invalid("Core 快照分页游标缺失或未推进")
            seen.add(next_cursor)
            cursor = next_cursor
