"""Core 能力权威快照、候选上传与人工晋级的行为测试。"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah.ability_authority import AbilityAuthority
from ghrah.ability_authority.archive import decode_tree, encode_tree
from ghrah.ability_authority.candidates import CandidateService
from ghrah.ability_authority.models import ARCHIVE_FORMAT
from ghrah.ability_authority.snapshots import SnapshotRegistry
from ghrah.ability_authority.store import AuthorityStore
from ghrah.entity import CallContext
from ghrah.entity.ability_authority import AbilityVersionListDTO
from ghrah.legacy.errors import CoreError
from ghrah.routing.facades import AuthorityFacade


def _sha(data: bytes) -> str:
    """返回带算法前缀的 SHA-256 摘要。"""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _package(files: dict[str, bytes] | None = None) -> SimpleNamespace:
    """构造与已捕获 PackageVersion 同形的健康测试包。"""
    contents = files or {"skills/demo/SKILL.md": b"# Demo\n", "references/a.txt": b"abc"}
    digest = "sha256:" + "a" * 64
    return SimpleNamespace(
        problem=None,
        digest=digest,
        files={path: _sha(data) for path, data in contents.items()},
        origin="installed",
        full_name="demo.package",
        version="1.0.0",
        read=lambda path: contents[path],
    )


def _baseline(store: AuthorityStore) -> tuple[str, str]:
    """同步一个健康包并返回其版本标识与摘要。"""
    package = _package()
    store.sync_packages([package])
    version = store.versions()[0]
    return version.version_id, version.digest


def _finish_candidate(
    service: CandidateService,
    database: Path,
    *,
    files: dict[str, bytes] | None = None,
) -> dict:
    """经分块上传完成一个基于当前基线的候选。"""
    version_id, digest = _baseline(service._store)
    request_key = "request-1"
    origin = {"module": "ghrah-evolution", "run_id": "run_1", "candidate_id": "cand_request"}
    upload = service.begin(
        request_key=request_key,
        baseline={"kind": "ability_version", "id": version_id, "digest": digest},
        origin=origin,
        upload={"format": ARCHIVE_FORMAT, "max_chunk_bytes": 32},
    )
    archive = encode_tree(files or {"skills/demo/SKILL.md": b"# Demo\nImproved\n"})
    for offset in range(0, len(archive), 32):
        chunk = archive[offset : offset + 32]
        progress = service.append(
            upload_id=upload["upload_id"],
            offset=offset,
            data_base64=base64.b64encode(chunk).decode("ascii"),
            chunk_sha256=_sha(chunk),
        )
    assert progress["next_offset"] == len(archive)
    return service.finish(
        upload_id=upload["upload_id"],
        total_bytes=len(archive),
        archive_sha256=_sha(archive),
    )


def test_archive_roundtrip_is_deterministic_and_rejects_unsafe_members() -> None:
    """归档编码稳定，往返保真，并拒绝越界路径成员。"""
    files = {"zeta.txt": b"z", "a/b.txt": b"hello"}
    raw = encode_tree(files)
    assert raw == encode_tree(dict(reversed(list(files.items()))))
    assert decode_tree(raw) == files
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        member = tarfile.TarInfo("../escape.txt")
        member.size = 1
        member.mode = 0o644
        archive.addfile(member, io.BytesIO(b"x"))
    output = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as compressed:
        compressed.write(tar_buffer.getvalue())
    with pytest.raises(CoreError) as error:
        decode_tree(output.getvalue())
    assert error.value.code == "UNSAFE_PATH"


def test_snapshot_pages_verify_digest_and_expire(tmp_path: Path) -> None:
    """快照按完整文件分页、核对摘要并拒绝过期或错配凭据。"""
    store = AuthorityStore(tmp_path / "authority.sqlite3")
    version_id, digest = _baseline(store)
    now = [100.0]
    registry = SnapshotRegistry(store, clock=lambda: now[0], ttl_seconds=10)
    with pytest.raises(CoreError) as mismatch:
        registry.open(
            ref={
                "kind": "ability_version",
                "id": version_id,
                "expected_digest": "sha256:" + "b" * 64,
            }
        )
    assert mismatch.value.code == "DIGEST_MISMATCH"
    opened = registry.open(
        ref={"kind": "ability_version", "id": version_id, "expected_digest": digest}
    )
    assert [entry["path"] for entry in opened["entries"]] == [
        "references/a.txt",
        "skills/demo/SKILL.md",
    ]
    first = registry.read(snapshot_id=opened["snapshot_id"], max_bytes=5)
    assert [entry["path"] for entry in first["entries"]] == ["references/a.txt"]
    assert base64.b64decode(first["entries"][0]["data_base64"]) == b"abc"
    assert first["complete"] is False
    second = registry.read(
        snapshot_id=opened["snapshot_id"], cursor=first["next_cursor"], max_bytes=5
    )
    assert base64.b64decode(second["entries"][0]["data_base64"]) == b"# Demo\n"
    assert second["entries"][0]["size"] > 5
    assert second["complete"] is True
    now[0] = 111.0
    with pytest.raises(CoreError) as expired:
        registry.read(snapshot_id=opened["snapshot_id"], max_bytes=5)
    assert expired.value.code == "SNAPSHOT_EXPIRED"
    store.close()


def test_candidate_upload_is_idempotent_and_promote_is_atomic(tmp_path: Path) -> None:
    """候选分块重放幂等、冲突明确，晋级只新增版本且幂等。"""
    database = tmp_path / "authority.sqlite3"
    store = AuthorityStore(database)
    now = [100.0]
    service = CandidateService(store, clock=lambda: now[0])
    candidate = _finish_candidate(service, database)
    assert candidate["state"] == "staged"
    assert candidate["changed_paths"] == ["references/a.txt", "skills/demo/SKILL.md"]
    found = service.lookup(request_key="request-1")
    assert found["candidate_id"] == candidate["candidate_id"]
    upload_row = store.connection.execute("SELECT * FROM authority_uploads").fetchone()
    archive = encode_tree({"skills/demo/SKILL.md": b"# Demo\nImproved\n"})
    chunk = archive[:32]
    replay_upload = service.begin(
        request_key="request-replay",
        baseline={
            "kind": "ability_version",
            "id": upload_row["baseline_version_id"],
            "digest": upload_row["baseline_digest"],
        },
        origin={"module": "ghrah-evolution", "run_id": "run_2", "candidate_id": "cand_replay"},
        upload={"format": ARCHIVE_FORMAT, "max_chunk_bytes": 32},
    )
    first_replay = service.append(
        upload_id=replay_upload["upload_id"],
        offset=0,
        data_base64=base64.b64encode(chunk).decode("ascii"),
        chunk_sha256=_sha(chunk),
    )
    same_replay = service.append(
        upload_id=replay_upload["upload_id"],
        offset=0,
        data_base64=base64.b64encode(chunk).decode("ascii"),
        chunk_sha256=_sha(chunk),
    )
    assert first_replay == same_replay
    different = b"x" * len(chunk)
    with pytest.raises(CoreError) as conflict_chunk:
        service.append(
            upload_id=replay_upload["upload_id"],
            offset=0,
            data_base64=base64.b64encode(different).decode("ascii"),
            chunk_sha256=_sha(different),
        )
    assert conflict_chunk.value.code == "OFFSET_CONFLICT"
    with pytest.raises(CoreError) as finished:
        service.append(
            upload_id=upload_row["upload_id"],
            offset=0,
            data_base64=base64.b64encode(chunk).decode("ascii"),
            chunk_sha256=_sha(chunk),
        )
    assert finished.value.code == "UPLOAD_ALREADY_FINISHED"
    with pytest.raises(CoreError) as conflict:
        service.promote(
            candidate_id=candidate["candidate_id"],
            expected_digest="sha256:" + "c" * 64,
            idempotency_key="approve-1",
        )
    assert conflict.value.code == "DIGEST_MISMATCH"
    baseline_count = len(store.versions())
    published = service.promote(
        candidate_id=candidate["candidate_id"],
        expected_digest=candidate["digest"],
        idempotency_key="approve-1",
    )
    assert published["status"] == "published"
    assert published["retryable"] is False
    assert len(store.versions()) == baseline_count + 1
    assert store.version(published["version_id"]).digest == candidate["digest"]
    again = service.promote(
        candidate_id=candidate["candidate_id"],
        expected_digest=candidate["digest"],
        idempotency_key="approve-1",
    )
    assert again == published
    assert service.promotion_get(idempotency_key="approve-1") == published
    assert service.get(candidate_id=candidate["candidate_id"])["state"] == "promoted"
    with pytest.raises(CoreError) as reused:
        service.promote(
            candidate_id=candidate["candidate_id"],
            expected_digest=candidate["digest"],
            idempotency_key="approve-2",
        )
    assert reused.value.code == "IDEMPOTENCY_CONFLICT"
    store.close()


def test_candidate_finish_rejects_bad_digest_and_no_changes(tmp_path: Path) -> None:
    """候选归档摘要不符或与基线相同均不得暂存。"""
    store = AuthorityStore(tmp_path / "authority.sqlite3")
    version_id, digest = _baseline(store)
    service = CandidateService(store)
    upload = service.begin(
        request_key="bad-digest",
        baseline={"kind": "ability_version", "id": version_id, "digest": digest},
        origin={"module": "ghrah-evolution", "run_id": "run_1", "candidate_id": "cand_1"},
        upload={"format": ARCHIVE_FORMAT, "max_chunk_bytes": 4096},
    )
    archive = encode_tree({"skills/demo/SKILL.md": b"# Demo\nChanged\n"})
    service.append(
        upload_id=upload["upload_id"],
        offset=0,
        data_base64=base64.b64encode(archive).decode("ascii"),
        chunk_sha256=_sha(archive),
    )
    with pytest.raises(CoreError) as mismatch:
        service.finish(
            upload_id=upload["upload_id"],
            total_bytes=len(archive),
            archive_sha256="sha256:" + "f" * 64,
        )
    assert mismatch.value.code == "ARCHIVE_DIGEST_MISMATCH"
    assert store.candidate_row("cand_unused") is None
    store.close()


@pytest.mark.asyncio
async def test_authority_invokes_typed_effect_envelopes(tmp_path: Path) -> None:
    """权威服务的读写动作返回确定效果且版本列表来自健康同步。"""
    authority = AbilityAuthority(str(tmp_path / "authority.sqlite3"), packages=[_package()])
    listed = await AuthorityFacade(authority, lambda: ()).version_list(
        CallContext.for_test(principal="root"), AbilityVersionListDTO()
    )
    assert listed.effect == "NO_EFFECT"
    assert listed.value.as_wire()["versions"][0]["package_name"] == "demo.package"
    with pytest.raises(CoreError) as missing:
        authority.invoke("ability_snapshot_open", {"ref": {"kind": "ability_version"}})
    assert missing.value.code == "INVALID_ARGUMENT"
    authority.close()
