"""候选上传、暂存与原子人工发布。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ghrah.ability_authority.archive import decode_tree
from ghrah.ability_authority.models import (
    ARCHIVE_FORMAT,
    MAX_ARCHIVE_BYTES,
    MAX_CHUNK_BYTES,
    digest_or_error,
    hex_or_prefixed_digest,
    new_id,
    now_iso,
    payload_hash,
    require_int,
    require_text,
    strict_mapping,
)
from ghrah.ability_authority.store import AuthorityStore
from ghrah.legacy.ability.package.digest import tree_digest
from ghrah.legacy.errors import CoreError


class CandidateService:
    """Core 唯一候选写者：块上传、完整性校验、暂存与不可变晋级。"""

    def __init__(self, store: AuthorityStore, clock: Callable[[], float] = time.time) -> None:
        """注入权威存储与可测试时钟。"""
        self._store = store
        self._clock = clock

    @staticmethod
    def _expiry_iso(epoch: float) -> str:
        """把过期时间转换为 UTC ISO 文本。"""
        return (
            datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        )

    def _upload_view(self, row: Any) -> dict[str, Any]:
        """把上传行投影为不泄露已写内容的进度视图。"""
        result: dict[str, Any] = {
            "upload_id": row["upload_id"],
            "status": row["status"],
            "next_offset": row["next_offset"],
            "max_chunk_bytes": row["max_chunk_bytes"],
            "expires_at": self._expiry_iso(row["expires_at"]),
        }
        if row["total_bytes"] is not None:
            result["total_bytes"] = row["total_bytes"]
        if row["candidate_id"] is not None:
            result["candidate_id"] = row["candidate_id"]
        return result

    def begin(
        self,
        *,
        request_key: str,
        baseline: dict[str, Any],
        origin: dict[str, Any],
        upload: dict[str, Any],
    ) -> dict[str, Any]:
        """以幂等请求键开始一次候选归档上传。"""
        request_key = require_text(request_key, "request_key")
        baseline = strict_mapping(baseline, "baseline", ("kind", "id", "digest"))
        if baseline["kind"] != "ability_version":
            raise CoreError("INVALID_ARGUMENT", "候选基线必须是 ability_version")
        baseline_id = require_text(baseline["id"], "baseline.id")
        baseline_digest = digest_or_error(baseline["digest"], "baseline.digest")
        origin = strict_mapping(origin, "origin", ("module", "run_id", "candidate_id"))
        normalized_origin = {
            key: require_text(origin[key], f"origin.{key}")
            for key in ("module", "run_id", "candidate_id")
        }
        upload = strict_mapping(upload, "upload", ("format", "max_chunk_bytes"))
        if upload["format"] != ARCHIVE_FORMAT:
            raise CoreError("INVALID_ARGUMENT", "不支持的候选归档格式")
        max_chunk = require_int(
            upload["max_chunk_bytes"], "upload.max_chunk_bytes", minimum=1, maximum=MAX_CHUNK_BYTES
        )
        version = self._store.require_version(baseline_id)
        if version.digest != baseline_digest:
            raise CoreError("DIGEST_MISMATCH", "基线版本摘要不匹配")
        payload = {
            "baseline": {"kind": "ability_version", "id": baseline_id, "digest": baseline_digest},
            "origin": normalized_origin,
            "upload": {"format": ARCHIVE_FORMAT, "max_chunk_bytes": max_chunk},
        }
        request_digest = payload_hash(payload)
        existing = self._store.connection.execute(
            "SELECT * FROM authority_uploads WHERE request_key = ?", (request_key,)
        ).fetchone()
        if existing is not None:
            if existing["payload_hash"] != request_digest:
                raise CoreError("IDEMPOTENCY_CONFLICT", "相同请求键对应了不同上传参数")
            if existing["status"] == "open" and existing["expires_at"] <= self._clock():
                raise CoreError("UPLOAD_EXPIRED", "候选上传已过期")
            return self._upload_view(existing)
        upload_id = new_id("upl")
        created = now_iso()
        expires = self._clock() + 3600.0
        with self._store.transaction() as connection:
            connection.execute(
                "INSERT INTO authority_uploads(upload_id, request_key, payload_hash, "
                "baseline_version_id, baseline_digest, origin_json, upload_format, "
                "max_chunk_bytes, status, next_offset, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, ?, ?)",
                (
                    upload_id,
                    request_key,
                    request_digest,
                    baseline_id,
                    baseline_digest,
                    json.dumps(normalized_origin, ensure_ascii=False, sort_keys=True),
                    ARCHIVE_FORMAT,
                    max_chunk,
                    created,
                    expires,
                ),
            )
        row = self._store.connection.execute(
            "SELECT * FROM authority_uploads WHERE upload_id = ?", (upload_id,)
        ).fetchone()
        return self._upload_view(row)

    def _upload(self, upload_id: str) -> Any:
        """读取上传行或报告不存在。"""
        row = self._store.connection.execute(
            "SELECT * FROM authority_uploads WHERE upload_id = ?", (upload_id,)
        ).fetchone()
        if row is None:
            raise CoreError("NOT_FOUND", "候选上传不存在")
        return row

    def append(
        self, *, upload_id: str, offset: int, data_base64: str, chunk_sha256: str
    ) -> dict[str, Any]:
        """按偏移追加一个校验块，同块重试保持幂等。"""
        upload_id = require_text(upload_id, "upload_id")
        offset = require_int(offset, "offset")
        expected_hash = hex_or_prefixed_digest(chunk_sha256, "chunk_sha256")
        if not isinstance(data_base64, str):
            raise CoreError("INVALID_ARGUMENT", "data_base64 必须是字符串")
        try:
            data = base64.b64decode(data_base64.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise CoreError("INVALID_ARGUMENT", "候选分块不是有效 base64") from exc
        row = self._upload(upload_id)
        if row["status"] != "open":
            raise CoreError("UPLOAD_ALREADY_FINISHED", "候选上传已经完成")
        if row["expires_at"] <= self._clock():
            raise CoreError("UPLOAD_EXPIRED", "候选上传已过期")
        if not data or len(data) > row["max_chunk_bytes"]:
            raise CoreError("INVALID_ARGUMENT", "候选分块大小超出约定范围")
        if "sha256:" + hashlib.sha256(data).hexdigest() != expected_hash:
            raise CoreError("CHUNK_DIGEST_MISMATCH", "候选分块摘要不匹配")
        next_offset: int = row["next_offset"]
        if offset < next_offset:
            old = self._store.connection.execute(
                "SELECT data, sha256 FROM authority_chunks WHERE upload_id = ? AND offset = ?",
                (upload_id, offset),
            ).fetchone()
            if old is None or bytes(old["data"]) != data or old["sha256"] != expected_hash:
                raise CoreError("OFFSET_CONFLICT", "候选分块重放了不同的内容")
            return self._upload_view(row)
        if offset != next_offset:
            raise CoreError("OFFSET_CONFLICT", f"候选分块期望偏移 {next_offset}")
        if next_offset + len(data) > MAX_ARCHIVE_BYTES:
            raise CoreError("ARCHIVE_TOO_LARGE", "候选归档超过大小上限")
        with self._store.transaction() as connection:
            connection.execute(
                "INSERT INTO authority_chunks(upload_id, offset, size, sha256, data) "
                "VALUES (?, ?, ?, ?, ?)",
                (upload_id, offset, len(data), expected_hash, data),
            )
            connection.execute(
                "UPDATE authority_uploads SET next_offset = ? WHERE upload_id = ?",
                (next_offset + len(data), upload_id),
            )
        return self._upload_view(self._upload(upload_id))

    def _candidate_view(self, row: Any) -> dict[str, Any]:
        """把候选行投影为协议结果。"""
        result: dict[str, Any] = {
            "candidate_id": row["candidate_id"],
            "digest": row["digest"],
            "state": row["state"],
            "baseline": {
                "kind": "ability_version",
                "id": row["baseline_version_id"],
                "digest": row["baseline_digest"],
            },
            "origin": json.loads(row["origin_json"]),
            "changed_paths": json.loads(row["changed_paths_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if row["version_id"] is not None:
            result["version_id"] = row["version_id"]
        return result

    def finish(self, *, upload_id: str, total_bytes: int, archive_sha256: str) -> dict[str, Any]:
        """校验归档与基线差异后生成不可变候选，不激活任何版本。"""
        upload_id = require_text(upload_id, "upload_id")
        total_bytes = require_int(total_bytes, "total_bytes", maximum=MAX_ARCHIVE_BYTES)
        expected_hash = hex_or_prefixed_digest(archive_sha256, "archive_sha256")
        row = self._upload(upload_id)
        if row["status"] == "completed":
            if row["total_bytes"] != total_bytes or row["archive_sha256"] != expected_hash:
                raise CoreError("IDEMPOTENCY_CONFLICT", "已完成上传的收尾参数不一致")
            candidate = self._store.candidate_row(row["candidate_id"])
            if candidate is None:
                raise CoreError("NOT_FOUND", "已上传的候选不存在")
            return self._candidate_view(candidate)
        if row["expires_at"] <= self._clock():
            raise CoreError("UPLOAD_EXPIRED", "候选上传已过期")
        if row["next_offset"] != total_bytes:
            raise CoreError("UPLOAD_INCOMPLETE", "候选归档分块尚未完整到达")
        chunks = self._store.connection.execute(
            "SELECT data FROM authority_chunks WHERE upload_id = ? ORDER BY offset", (upload_id,)
        ).fetchall()
        raw = b"".join(bytes(chunk["data"]) for chunk in chunks)
        if len(raw) != total_bytes or "sha256:" + hashlib.sha256(raw).hexdigest() != expected_hash:
            raise CoreError("ARCHIVE_DIGEST_MISMATCH", "候选归档摘要不匹配")
        files = decode_tree(raw)
        file_hashes = {
            path: "sha256:" + hashlib.sha256(data).hexdigest() for path, data in files.items()
        }
        digest = tree_digest(file_hashes)
        base = self._store.require_version(row["baseline_version_id"])
        _, baseline_entries = self._store.tree_digest(base.tree_id)
        old_hashes = {entry["path"]: entry["sha256"] for entry in baseline_entries}
        changed = sorted(
            (
                path
                for path in set(old_hashes) | set(file_hashes)
                if old_hashes.get(path) != file_hashes.get(path)
            ),
            key=lambda path: path.encode("utf-8"),
        )
        if not changed:
            raise CoreError("NO_CHANGES", "候选归档与基线完全一致")
        candidate_id = new_id("cand")
        timestamp = now_iso()
        with self._store.transaction() as connection:
            self._store.insert_tree(connection, candidate_id, digest, files, timestamp)
            connection.execute(
                "INSERT INTO authority_candidates(candidate_id, tree_id, digest, state, "
                "baseline_version_id, baseline_digest, origin_json, changed_paths_json, "
                "created_at, updated_at) VALUES (?, ?, ?, 'staged', ?, ?, ?, ?, ?, ?)",
                (
                    candidate_id,
                    candidate_id,
                    digest,
                    row["baseline_version_id"],
                    row["baseline_digest"],
                    row["origin_json"],
                    json.dumps(changed, ensure_ascii=False),
                    timestamp,
                    timestamp,
                ),
            )
            connection.execute(
                "UPDATE authority_uploads SET status = 'completed', total_bytes = ?, "
                "archive_sha256 = ?, candidate_id = ? WHERE upload_id = ?",
                (total_bytes, expected_hash, candidate_id, upload_id),
            )
            connection.execute("DELETE FROM authority_chunks WHERE upload_id = ?", (upload_id,))
        return self._candidate_view(self._store.candidate_row(candidate_id))

    def get(self, *, candidate_id: str) -> dict[str, Any]:
        """读取候选身份、基线与差异路径。"""
        row = self._store.candidate_row(require_text(candidate_id, "candidate_id"))
        if row is None:
            raise CoreError("NOT_FOUND", "候选不存在")
        return self._candidate_view(row)

    def lookup(self, *, request_key: str) -> dict[str, Any]:
        """按候选创建请求键返回已经暂存的候选。"""
        row = self._store.connection.execute(
            "SELECT candidate_id FROM authority_uploads WHERE request_key = ?", (request_key,)
        ).fetchone()
        if row is None or row["candidate_id"] is None:
            raise CoreError("NOT_FOUND", "请求键没有已完成候选")
        return self.get(candidate_id=row["candidate_id"])

    @staticmethod
    def _promotion_view(row: Any) -> dict[str, Any]:
        """把发布记录投影为幂等结果。"""
        result: dict[str, Any] = {
            "promotion_id": row["promotion_id"],
            "status": row["status"],
            "version_id": row["version_id"],
            "version_label": row["version_label"],
            "retryable": False,
        }
        return result

    def promote(
        self, *, candidate_id: str, expected_digest: str, idempotency_key: str
    ) -> dict[str, Any]:
        """将摘要匹配的暂存候选原子晋级为不可变版本，不自动激活。"""
        candidate_id = require_text(candidate_id, "candidate_id")
        expected_digest = digest_or_error(expected_digest, "expected_digest")
        idempotency_key = require_text(idempotency_key, "idempotency_key")
        connection = self._store.connection
        existing = connection.execute(
            "SELECT * FROM authority_promotions WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        if existing is not None:
            if (
                existing["candidate_id"] != candidate_id
                or existing["expected_digest"] != expected_digest
            ):
                raise CoreError("IDEMPOTENCY_CONFLICT", "相同幂等键对应了不同候选或摘要")
            return self._promotion_view(existing)
        candidate = self._store.candidate_row(candidate_id)
        if candidate is None:
            raise CoreError("NOT_FOUND", "候选不存在")
        if candidate["digest"] != expected_digest:
            raise CoreError("DIGEST_MISMATCH", "候选已变化，请重新读取后再发布")
        if candidate["state"] == "promoted":
            prior = connection.execute(
                "SELECT * FROM authority_promotions WHERE candidate_id = ? "
                "ORDER BY created_at LIMIT 1",
                (candidate_id,),
            ).fetchone()
            if prior is not None:
                if prior["idempotency_key"] != idempotency_key:
                    raise CoreError("IDEMPOTENCY_CONFLICT", "候选已经由其他幂等键晋级")
                return self._promotion_view(prior)
            raise CoreError("NOT_FOUND", "候选已晋级但缺少发布记录")
        if candidate["state"] != "staged":
            raise CoreError("INVALID_STATE", "只有暂存候选可以发布")
        version_id = new_id("ver")
        promotion_id = self._store.new_promotion_id()
        baseline = self._store.require_version(candidate["baseline_version_id"])
        label = f"{baseline.package_name or baseline.label}@{version_id[-8:]}"
        timestamp = now_iso()
        with self._store.transaction() as tx:
            tx.execute(
                "INSERT INTO authority_versions(version_id, tree_id, digest, label, package_name, "
                "package_version, origin, baseline_version_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, NULL, 'promoted', ?, ?)",
                (
                    version_id,
                    candidate["tree_id"],
                    candidate["digest"],
                    label,
                    baseline.package_name,
                    baseline.version_id,
                    timestamp,
                ),
            )
            tx.execute(
                "UPDATE authority_candidates SET state = 'promoted', version_id = ?, "
                "updated_at = ? WHERE candidate_id = ?",
                (version_id, timestamp, candidate_id),
            )
            tx.execute(
                "INSERT INTO authority_promotions(promotion_id, idempotency_key, candidate_id, "
                "expected_digest, status, version_id, version_label, created_at) "
                "VALUES (?, ?, ?, ?, 'published', ?, ?, ?)",
                (
                    promotion_id,
                    idempotency_key,
                    candidate_id,
                    expected_digest,
                    version_id,
                    label,
                    timestamp,
                ),
            )
        return {
            "promotion_id": promotion_id,
            "status": "published",
            "version_id": version_id,
            "version_label": label,
            "retryable": False,
        }

    def promotion_get(self, *, idempotency_key: str) -> dict[str, Any]:
        """按幂等键查询人工发布的已知结果。"""
        row = self._store.connection.execute(
            "SELECT * FROM authority_promotions WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        if row is None:
            raise CoreError("NOT_FOUND", "发布记录不存在")
        return self._promotion_view(row)
