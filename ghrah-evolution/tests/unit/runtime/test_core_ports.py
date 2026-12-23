"""Core 能力权威端口适配器的协议、分页、归档与失败归一化测试。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import tarfile
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ghrah_evolution.core_ports import KernelCoreBinding
from ghrah_evolution.ports import PortUnavailable, StageRequest, UnavailableEvidenceReader
from ghrah_evolution.runtime import EvolutionRuntimeConfig, build_runtime
from ghrah_evolution.worker import RuntimePorts
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord

BASELINE = "sha256:" + "a" * 64
MEMBER = "skills/demo/SKILL.md"
ORIGINAL = b"# Demo\n"
PATCHED = b"# Demo\nImproved\n"
PATCHED_DIGEST = "sha256:" + hashlib.sha256(PATCHED).hexdigest()


class FakeCaller:
    """记录授权句柄与动作，并按预设回执驱动绑定。"""

    def __init__(self, outcomes: dict[str, Any]):
        self.outcomes = outcomes
        self.opened: list[tuple[str, list[str] | None]] = []
        self.calls: list[tuple[str, str, Any]] = []
        self.closed: list[str] = []

    async def open_receipt(self, path: str, *, actions: list[str] | None = None) -> dict[str, Any]:
        self.opened.append((path, actions))
        return {"handle_id": "handle-1"}

    async def close(self, handle: str) -> dict[str, Any]:
        self.closed.append(handle)
        return {}

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        self.calls.append((handle, action, arguments))
        outcome = self.outcomes[action]
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(arguments)
        return deepcopy(outcome)


def _binding(outcomes: dict[str, Any]) -> tuple[KernelCoreBinding, FakeCaller]:
    caller = FakeCaller(outcomes)
    return KernelCoreBinding(caller, path="/scheme/ability/default"), caller


def _snapshot_outcomes(data: bytes = ORIGINAL, **overrides: Any) -> dict[str, Any]:
    ref = {"kind": "ability_version", "id": "ver_1", "digest": BASELINE}
    metadata = [{"path": MEMBER, "sha256": "sha256:" + hashlib.sha256(data).hexdigest()}]
    opened = {"snapshot_id": "snap-1", "subject": ref, "entries": metadata}
    opened.update(overrides.pop("opened", {}))
    entry = {
        "path": MEMBER,
        "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "data_base64": base64.b64encode(data).decode("ascii"),
    }
    entry.update(overrides.pop("entry", {}))
    page = {"subject": ref, "entries": [entry], "next_cursor": None, "complete": True}
    page.update(overrides.pop("page", {}))
    return {"ability_snapshot_open": opened, "ability_snapshot_read": page}


def _request(**overrides: Any) -> StageRequest:
    values: dict[str, Any] = {
        "request_key": "evolution:stage:cand_local",
        "candidate_id": "cand_local",
        "run_id": "run_1",
        "baseline_version_id": "ver_1",
        "baseline_digest": BASELINE,
        "target_member": MEMBER,
        "original": ORIGINAL,
        "patched": PATCHED,
        "patched_sha256": hashlib.sha256(PATCHED).hexdigest(),
        "draft": {"summary": "improve"},
    }
    values.update(overrides)
    return StageRequest(**values)


def _candidate_view(**overrides: Any) -> dict[str, Any]:
    view: dict[str, Any] = {
        "candidate_id": "cand_remote",
        "digest": PATCHED_DIGEST,
        "state": "staged",
        "changed_paths": [MEMBER],
        "baseline": {"kind": "ability_version", "id": "ver_1", "digest": BASELINE},
        "origin": {
            "module": "ghrah-evolution",
            "run_id": "run_1",
            "candidate_id": "cand_local",
        },
    }
    view.update(overrides)
    return view


def _decode_archive(raw: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        return {
            member.name: archive.extractfile(member).read()
            for member in archive.getmembers()
            if member.isfile()
        }


def test_evidence_pages_and_remote_failure_normalization() -> None:
    """证据分页保留省略计数；远程忙碌可重试而协议拒绝不可重试。"""
    page = {
        "items": [{"seq": 1, "kind": "message", "turn_id": "turn-1"}],
        "next_cursor": None,
        "complete": True,
        "omitted_count": 2,
    }
    binding, caller = _binding({"agent_evidence_read": page})
    source = {"project_id": "p1", "agent_id": "a1", "branch_id": "b1"}
    result = asyncio.run(binding.read(source, cursor=None, limit=50))
    assert result.items == tuple(page["items"])
    assert (result.next_cursor, result.complete, result.omitted_count) == (None, True, 2)
    assert caller.calls[0][1:] == ("agent_evidence_read", {"source": source, "limit": 50})
    assert caller.opened == [("/scheme/ability/default", ["agent_evidence_read"])]
    assert caller.closed == ["handle-1"]

    busy, _ = _binding({"agent_evidence_read": RemoteError(ErrorRecord("BUSY", "权威库正忙"))})
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(busy.read(source, cursor=None, limit=50))
    assert (captured.value.code, captured.value.retryable) == ("BUSY", True)

    denied, _ = _binding(
        {"agent_evidence_read": RemoteError(ErrorRecord("ACCESS_DENIED", "无权读取"))}
    )
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(denied.read(source, cursor=None, limit=50))
    assert (captured.value.code, captured.value.retryable) == ("ACCESS_DENIED", False)


@pytest.mark.parametrize(
    "page",
    [
        None,
        {"items": "invalid", "complete": True},
        {"items": [], "complete": True, "next_cursor": "unexpected"},
        {"items": [], "complete": False, "next_cursor": None},
        {"items": [], "complete": True, "omitted_count": -1},
    ],
)
def test_evidence_rejects_malformed_payload_without_retry(page: object) -> None:
    """畸形或矛盾的证据回执不能被当成空页或成功。"""
    binding, caller = _binding({"agent_evidence_read": page})
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(binding.read({}, cursor=None, limit=50))
    assert captured.value.code == "AUTHORITY_PROTOCOL_INVALID"
    assert captured.value.retryable is False
    assert caller.closed == ["handle-1"]


def test_baseline_and_stage_roundtrip_full_archive() -> None:
    """基线按摘要读回；暂存基于完整目录树替换目标成员并逐块确认偏移。"""
    baseline_files = {MEMBER: ORIGINAL, "references/a.txt": b"abc"}
    archive_chunks: list[bytes] = []
    observed: dict[str, Any] = {}

    def open_snapshot(arguments: Any) -> dict[str, Any]:
        assert arguments == {
            "ref": {"kind": "ability_version", "id": "ver_1", "expected_digest": BASELINE}
        }
        return {
            "snapshot_id": "snap-1",
            "subject": {"kind": "ability_version", "id": "ver_1", "digest": BASELINE},
            "entries": [],
        }

    def read_snapshot(arguments: Any) -> dict[str, Any]:
        if "cursor" not in arguments:
            first = [MEMBER, "references/a.txt"][0]
            return {
                "subject": {"kind": "ability_version", "id": "ver_1", "digest": BASELINE},
                "entries": [
                    {
                        "path": first,
                        "sha256": "sha256:" + hashlib.sha256(ORIGINAL).hexdigest(),
                        "size": len(ORIGINAL),
                        "data_base64": base64.b64encode(ORIGINAL).decode(),
                    }
                ],
                "next_cursor": "1",
                "complete": False,
            }
        data = baseline_files["references/a.txt"]
        return {
            "subject": {"kind": "ability_version", "id": "ver_1", "digest": BASELINE},
            "entries": [
                {
                    "path": "references/a.txt",
                    "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                    "data_base64": base64.b64encode(data).decode(),
                }
            ],
            "next_cursor": None,
            "complete": True,
        }

    def begin(arguments: Any) -> dict[str, Any]:
        observed["begin"] = arguments
        return {"status": "open", "upload_id": "upload-1", "next_offset": 0, "max_chunk_bytes": 5}

    def append(arguments: Any) -> dict[str, Any]:
        raw = base64.b64decode(arguments["data_base64"])
        assert arguments["offset"] == sum(map(len, archive_chunks))
        assert arguments["chunk_sha256"] == "sha256:" + hashlib.sha256(raw).hexdigest()
        assert len(raw) <= 5
        archive_chunks.append(raw)
        return {
            "status": "open",
            "upload_id": "upload-1",
            "next_offset": sum(map(len, archive_chunks)),
        }

    def finish(arguments: Any) -> dict[str, Any]:
        raw = b"".join(archive_chunks)
        assert arguments == {
            "upload_id": "upload-1",
            "total_bytes": len(raw),
            "archive_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        }
        observed["archive"] = _decode_archive(raw)
        return _candidate_view()

    outcomes = {
        "ability_snapshot_open": open_snapshot,
        "ability_snapshot_read": read_snapshot,
        "ability_candidate_begin": begin,
        "ability_candidate_append": append,
        "ability_candidate_finish": finish,
    }
    binding, caller = _binding(outcomes)
    baseline = asyncio.run(
        binding.read_baseline(version_id="ver_1", digest=BASELINE, member=MEMBER)
    )
    assert baseline.text == ORIGINAL
    assert (baseline.version_id, baseline.digest, baseline.member) == ("ver_1", BASELINE, MEMBER)
    staged = asyncio.run(binding.stage(_request()))
    assert staged.candidate_id == "cand_remote"
    assert staged.digest == PATCHED_DIGEST
    assert staged.changed_paths == (MEMBER,)
    assert observed["archive"] == {
        MEMBER: PATCHED,
        "references/a.txt": baseline_files["references/a.txt"],
    }
    assert observed["begin"] == {
        "request_key": "evolution:stage:cand_local",
        "baseline": {"kind": "ability_version", "id": "ver_1", "digest": BASELINE},
        "origin": {
            "module": "ghrah-evolution",
            "run_id": "run_1",
            "candidate_id": "cand_local",
        },
        "upload": {"format": "ghrah-tree+gzip/v1", "max_chunk_bytes": 65536},
    }
    assert len(caller.closed) == len(caller.calls)
    assert all(handle == "handle-1" for handle in caller.closed)


def test_stage_recovers_completed_upload_and_rejects_mismatches() -> None:
    """已完成上传只查回候选；错误摘要、错基线及身份不符在本地或协议层拒绝。"""
    outcomes = _snapshot_outcomes()
    outcomes["ability_candidate_begin"] = {
        "status": "completed",
        "upload_id": "upload-old",
        "candidate_id": "cand_existing",
    }
    outcomes["ability_candidate_get"] = _candidate_view(candidate_id="cand_existing")
    binding, caller = _binding(outcomes)
    result = asyncio.run(binding.stage(_request()))
    assert result.candidate_id == "cand_existing"
    assert [name for _, name, _ in caller.calls][-2:] == [
        "ability_candidate_begin",
        "ability_candidate_get",
    ]

    wrong_request, wrong_caller = _binding(outcomes)
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(wrong_request.stage(_request(patched_sha256="0" * 64)))
    assert captured.value.code == "STAGE_REQUEST_INVALID"
    assert captured.value.retryable is False
    assert wrong_caller.calls == []

    mismatch, _ = _binding(_snapshot_outcomes(data=b"different"))
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(mismatch.stage(_request()))
    assert captured.value.code == "BASELINE_MISMATCH"
    assert captured.value.retryable is False

    bad_view, _ = _binding(
        {
            **_snapshot_outcomes(),
            "ability_candidate_begin": outcomes["ability_candidate_begin"],
            "ability_candidate_get": _candidate_view(changed_paths=[MEMBER, "other.txt"]),
        }
    )
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(bad_view.stage(_request()))
    assert captured.value.code == "AUTHORITY_PROTOCOL_INVALID"


@pytest.mark.parametrize(
    "override",
    [
        {
            "opened": {
                "subject": {
                    "kind": "ability_version",
                    "id": "ver_1",
                    "digest": "sha256:" + "0" * 64,
                }
            }
        },
        {"entry": {"sha256": "sha256:" + "0" * 64}},
        {"entry": {"size": 999}},
        {"entry": {"data_base64": "not-base64!"}},
        {"entry": {"path": "../escape"}},
        {"page": {"complete": False, "next_cursor": "same"}},
    ],
)
def test_snapshot_rejects_malformed_or_mismatched_pages(override: dict[str, Any]) -> None:
    """快照身份、路径、摘要、大小、编码或分页任一不符均不可继续。"""
    binding, _ = _binding(_snapshot_outcomes(**override))
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(binding.read_baseline(version_id="ver_1", digest=BASELINE, member=MEMBER))
    assert captured.value.code == "AUTHORITY_PROTOCOL_INVALID"
    assert captured.value.retryable is False


def test_promotion_maps_published_pending_and_failures() -> None:
    """发布结果保留稳定身份与失败分类；未找到发布记录视为尚未完成。"""
    published = {
        "status": "published",
        "promotion_id": "promo-1",
        "version_id": "ver-2",
        "version_label": "demo.package@abc",
        "retryable": False,
    }
    binding, caller = _binding({"ability_promote": published})
    result = asyncio.run(
        binding.promote(candidate_id="cand-1", expected_digest=PATCHED_DIGEST, idempotency_key="k1")
    )
    assert (result.status, result.promotion_id, result.version_id, result.version_label) == (
        "published",
        "promo-1",
        "ver-2",
        "demo.package@abc",
    )
    assert caller.calls[0][1:] == (
        "ability_promote",
        {
            "candidate_id": "cand-1",
            "expected_digest": PATCHED_DIGEST,
            "idempotency_key": "k1",
        },
    )

    missing, _ = _binding(
        {"ability_promotion_get": RemoteError(ErrorRecord("NOT_FOUND", "尚无发布"))}
    )
    pending = asyncio.run(missing.get_promotion(idempotency_key="k1"))
    assert (pending.status, pending.version_id) == ("pending", None)

    busy, _ = _binding({"ability_promotion_get": RemoteError(ErrorRecord("BUSY", "请稍后查询"))})
    with pytest.raises(PortUnavailable) as captured:
        asyncio.run(busy.get_promotion(idempotency_key="k1"))
    assert (captured.value.code, captured.value.retryable) == ("BUSY", True)

    failed, _ = _binding({"ability_promote": {"status": "failed", "error_code": "DIGEST_MISMATCH"}})
    result = asyncio.run(
        failed.promote(candidate_id="cand-1", expected_digest=PATCHED_DIGEST, idempotency_key="k2")
    )
    assert (result.status, result.error_code, result.retryable) == (
        "failed",
        "DIGEST_MISMATCH",
        False,
    )


def test_core_binding_validates_wiring_and_runtime_config(tmp_path: Path) -> None:
    """配置校验路径与 Caller；绑定接入证据/基线/暂存/发布四项并允许显式端口覆盖。"""
    with pytest.raises(ValueError, match="Caller"):
        KernelCoreBinding(None, path="/scheme/ability/default")
    for path in ("", "scheme", "/bad path", "/trailing "):
        with pytest.raises(ValueError, match="资源路径"):
            KernelCoreBinding(object(), path=path)  # type: ignore[arg-type]

    base = {"evolution_db": str(tmp_path / "evolution.sqlite3")}
    for invalid in ("scheme", "/bad path", 7):
        with pytest.raises(ValueError, match="core_binding"):
            EvolutionRuntimeConfig.from_mapping({**base, "core_binding": invalid})
    configured = EvolutionRuntimeConfig.from_mapping({**base, "core_binding": "/core"})
    assert configured.core_binding == "/core"
    worker = SimpleNamespace(
        endpoint=object(), enrollment="e", caller=FakeCaller({}), configuration=base
    )
    wired = build_runtime(worker, {**base, "core_binding": "/core"})
    assert isinstance(wired.worker.ports.evidence, KernelCoreBinding)
    assert wired.worker.ports.evidence is wired.worker.ports.baseline
    assert wired.worker.ports.evidence is wired.worker.ports.stager
    assert wired.worker.ports.evidence is wired.worker.ports.publisher
    explicit = UnavailableEvidenceReader()
    runtime = build_runtime(
        worker,
        {**base, "core_binding": "/core"},
        ports=RuntimePorts(evidence=explicit),
    )
    assert runtime.worker.ports.evidence is explicit
    with pytest.raises(ValueError, match="Caller"):
        build_runtime(
            SimpleNamespace(endpoint=object(), enrollment="e", caller=None, configuration=base),
            {**base, "core_binding": "/core"},
        )
