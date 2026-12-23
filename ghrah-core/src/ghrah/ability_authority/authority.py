"""Core 能力权威服务的动作分发与生命周期封装。"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any

from ghrah.ability_authority.candidates import CandidateService
from ghrah.ability_authority.evidence import EvidenceProjector
from ghrah.ability_authority.snapshots import SnapshotRegistry
from ghrah.ability_authority.store import AuthorityStore, StoredVersion
from ghrah.entity import ActionOutcome
from ghrah.legacy.errors import CoreError

ACTIONS = (
    "ability_snapshot_open",
    "ability_snapshot_read",
    "ability_candidate_begin",
    "ability_candidate_append",
    "ability_candidate_finish",
    "ability_candidate_get",
    "ability_candidate_lookup",
    "ability_promote",
    "ability_promotion_get",
    "ability_version_list",
    "agent_evidence_read",
)
_EFFECTS = frozenset(
    (
        "ability_candidate_begin",
        "ability_candidate_append",
        "ability_candidate_finish",
        "ability_promote",
    )
)


class AbilityAuthority:
    """持有 Core 权威版本库并分发快照、候选与发布动作。"""

    def __init__(
        self,
        database: str,
        *,
        packages: Iterable[Any] = (),
        clock: Callable[[], float] = time.time,
        core_database: str | None = None,
    ) -> None:
        """打开权威库并同步调用方给出的已发布健康包版本。"""
        self.store = AuthorityStore(database)
        self._clock = clock
        self.refresh_packages(packages)
        self.candidates = CandidateService(self.store, clock=clock)
        self.snapshots = SnapshotRegistry(self.store, ttl_seconds=max(1.0, min(3600.0, 900.0)))
        self._evidence = (
            EvidenceProjector(core_database, self.store) if core_database is not None else None
        )
        self._handlers: dict[str, Callable[..., dict[str, Any]]] = {
            "ability_snapshot_open": self.snapshot_open,
            "ability_snapshot_read": self.snapshot_read,
            "ability_candidate_begin": self.candidate_begin,
            "ability_candidate_append": self.candidate_append,
            "ability_candidate_finish": self.candidate_finish,
            "ability_candidate_get": self.candidate_get,
            "ability_candidate_lookup": self.candidate_lookup,
            "ability_promote": self.promote,
            "ability_promotion_get": self.promotion_get,
            "ability_version_list": self.version_list,
            "agent_evidence_read": self.evidence_read,
        }

    def refresh_packages(self, packages: Iterable[Any]) -> None:
        """把当前捕获的健康已发布版本同步为副本，不覆盖既有不可变记录。"""
        self.store.sync_packages(packages)

    def close(self) -> None:
        """关闭权威数据库及只读证据连接。"""
        if self._evidence is not None:
            self._evidence.close()
            self._evidence = None
        self.store.close()

    def invoke(self, action: str, arguments: dict[str, Any]) -> ActionOutcome:
        """校验动作并返回显式结果信封。"""
        handler = self._handlers.get(action)
        if handler is None or not isinstance(arguments, dict):
            raise CoreError("NOT_SUPPORTED", "能力权威动作不存在")
        try:
            value = handler(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "能力权威动作的参数不完整或多余") from exc
        effect = "EFFECT_OCCURRED" if action in _EFFECTS else "NO_EFFECT"
        return ActionOutcome(value, effect)

    def snapshot_open(self, *, ref: dict[str, Any]) -> dict[str, Any]:
        """打开候选或已发布版本的只读快照。"""
        return self.snapshots.open(ref=ref)

    def snapshot_read(
        self, *, snapshot_id: str, max_bytes: int, cursor: str | None = None
    ) -> dict[str, Any]:
        """分页读取只读快照正文。"""
        return self.snapshots.read(snapshot_id=snapshot_id, cursor=cursor, max_bytes=max_bytes)

    def candidate_begin(
        self,
        *,
        request_key: str,
        baseline: dict[str, Any],
        origin: dict[str, Any],
        upload: dict[str, Any],
    ) -> dict[str, Any]:
        """幂等开始候选归档上传。"""
        return self.candidates.begin(
            request_key=request_key, baseline=baseline, origin=origin, upload=upload
        )

    def candidate_append(
        self, *, upload_id: str, offset: int, data_base64: str, chunk_sha256: str
    ) -> dict[str, Any]:
        """追加候选归档的严格顺序块。"""
        return self.candidates.append(
            upload_id=upload_id, offset=offset, data_base64=data_base64, chunk_sha256=chunk_sha256
        )

    def candidate_finish(
        self, *, upload_id: str, total_bytes: int, archive_sha256: str
    ) -> dict[str, Any]:
        """完成候选归档并暂存不可变目录树。"""
        return self.candidates.finish(
            upload_id=upload_id, total_bytes=total_bytes, archive_sha256=archive_sha256
        )

    def candidate_get(self, *, candidate_id: str) -> dict[str, Any]:
        """读取候选身份、基线与差异路径。"""
        return self.candidates.get(candidate_id=candidate_id)

    def candidate_lookup(self, *, request_key: str) -> dict[str, Any]:
        """按幂等请求键取回已暂存的候选。"""
        return self.candidates.lookup(request_key=request_key)

    def promote(
        self, *, candidate_id: str, expected_digest: str, idempotency_key: str
    ) -> dict[str, Any]:
        """把暂存候选人工晋级为已发布版本，不激活运行配置。"""
        return self.candidates.promote(
            candidate_id=candidate_id,
            expected_digest=expected_digest,
            idempotency_key=idempotency_key,
        )

    def promotion_get(self, *, idempotency_key: str) -> dict[str, Any]:
        """按幂等键查询发布结果。"""
        return self.candidates.promotion_get(idempotency_key=idempotency_key)

    def evidence_read(
        self, *, source: dict[str, Any], cursor: str | None = None, limit: int = 200
    ) -> dict[str, Any]:
        """只读导出固定执行代的规范证据前缀。"""
        if self._evidence is None:
            raise CoreError("EVIDENCE_UNAVAILABLE", "Core 执行证据读取尚未装配")
        return self._evidence.read(source=source, cursor=cursor, limit=limit)

    def version_list(self) -> dict[str, Any]:
        """列出权威库中全部已发布版本，供人工选择基线和检查对象。"""
        versions: list[StoredVersion] = list(self.store.versions())
        return {
            "versions": [
                {
                    "version_id": version.version_id,
                    "label": version.label,
                    "digest": version.digest,
                    "package_name": version.package_name,
                    "origin": version.origin,
                    "baseline_version_id": version.baseline_version_id,
                    "created_at": version.created_at,
                }
                for version in versions
            ]
        }
