"""不可变能力版本的只读快照租约与按文件分页。"""

from __future__ import annotations

import base64
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ghrah.ability_authority.models import (
    DIGEST_ALGORITHM,
    MAX_SNAPSHOT_PAGE_BYTES,
    digest_or_error,
    require_int,
    require_text,
    strict_mapping,
)
from ghrah.ability_authority.store import AuthorityStore
from ghrah.legacy.errors import CoreError


@dataclass(frozen=True, slots=True)
class _Lease:
    """一个进程内的只读快照访问凭据。"""

    kind: str
    subject_id: str
    digest: str
    tree_id: str
    entries: tuple[dict[str, Any], ...]
    expires_at: float


class SnapshotRegistry:
    """为质检等只读调用方签发短时能力树快照。"""

    def __init__(
        self,
        store: AuthorityStore,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_seconds: float = 900.0,
    ) -> None:
        """注入权威存储、单调时钟与租约时长。"""
        self._store = store
        self._clock = clock
        self._ttl = ttl_seconds
        self._leases: dict[str, _Lease] = {}

    def _subject(self, kind: str, subject_id: str) -> tuple[str, str]:
        """解析候选或已发布版本的树与摘要。"""
        if kind == "ability_version":
            version = self._store.require_version(subject_id)
            return version.tree_id, version.digest
        if kind == "ability_candidate":
            row = self._store.candidate_row(subject_id)
            if row is None:
                raise CoreError("NOT_FOUND", "候选不存在")
            return str(row["tree_id"]), str(row["digest"])
        raise CoreError("UNSUPPORTED_SUBJECT_KIND", "只支持候选或已发布版本快照")

    def open(self, *, ref: dict[str, Any]) -> dict[str, Any]:
        """核对对象类型与摘要后签发不可变只读快照凭据。"""
        ref = strict_mapping(ref, "ref", ("kind", "id", "expected_digest"))
        kind = require_text(ref["kind"], "ref.kind")
        subject_id = require_text(ref["id"], "ref.id")
        expected = digest_or_error(ref["expected_digest"], "ref.expected_digest")
        tree_id, digest = self._subject(kind, subject_id)
        if digest != expected:
            raise CoreError("DIGEST_MISMATCH", "对象当前摘要与期望摘要不一致")
        stored_digest, entries = self._store.tree_digest(tree_id)
        if stored_digest != digest:
            raise CoreError("SNAPSHOT_UNAVAILABLE", "不可变目录树摘要校验失败")
        token = secrets.token_urlsafe(24)
        now = self._clock()
        lease = _Lease(
            kind=kind,
            subject_id=subject_id,
            digest=digest,
            tree_id=tree_id,
            entries=tuple(entries),
            expires_at=now + self._ttl,
        )
        self._leases[token] = lease
        return {
            "snapshot_id": token,
            "subject": {"kind": kind, "id": subject_id, "digest": digest},
            "entries": entries,
            "digest_algorithm": DIGEST_ALGORITHM,
        }

    def read(
        self, *, snapshot_id: str, cursor: str | None = None, max_bytes: int
    ) -> dict[str, Any]:
        """按完整文件分页读取快照正文，单文件大于页预算时独占一页。"""
        snapshot_id = require_text(snapshot_id, "snapshot_id")
        max_bytes = require_int(max_bytes, "max_bytes", minimum=1, maximum=MAX_SNAPSHOT_PAGE_BYTES)
        lease = self._leases.get(snapshot_id)
        if lease is None or lease.expires_at <= self._clock():
            self._leases.pop(snapshot_id, None)
            raise CoreError("SNAPSHOT_EXPIRED", "快照凭据已过期，请重新打开")
        start = 0
        if cursor is not None:
            if not isinstance(cursor, str) or not cursor.isdecimal():
                raise CoreError("INVALID_ARGUMENT", "快照游标无效")
            start = int(cursor)
            if start < 0 or start > len(lease.entries):
                raise CoreError("INVALID_ARGUMENT", "快照游标超出范围")
        selected: list[dict[str, Any]] = []
        used = 0
        index = start
        while index < len(lease.entries):
            entry = lease.entries[index]
            if selected and used + int(entry["size"]) > max_bytes:
                break
            selected.append(entry)
            used += int(entry["size"])
            index += 1
        contents = self._store.tree_files(lease.tree_id, [entry["path"] for entry in selected])
        items: list[dict[str, Any]] = []
        for entry in selected:
            data = contents.get(entry["path"])
            if data is None:
                raise CoreError("SNAPSHOT_UNAVAILABLE", "不可变目录树缺少文件")
            items.append(
                {
                    "path": entry["path"],
                    "sha256": entry["sha256"],
                    "size": entry["size"],
                    "data_base64": base64.b64encode(data).decode("ascii"),
                }
            )
        complete = index >= len(lease.entries)
        return {
            "subject": {"kind": lease.kind, "id": lease.subject_id, "digest": lease.digest},
            "entries": items,
            "next_cursor": None if complete else str(index),
            "complete": complete,
        }
