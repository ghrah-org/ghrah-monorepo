"""质检持久化、动作契约与 worker 的集成测试。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ghrah_quality.app import InspectionService
from ghrah_quality.contracts import QualityError, sha256_digest
from ghrah_quality.domain.models import SnapshotEntry, SnapshotView, SubjectRef
from ghrah_quality.ports import SnapshotError
from ghrah_quality.runtime.store import QualityStore
from ghrah_quality.runtime.worker import QualityWorker

SKILL = (
    b"---\nname: reply-tone\ndescription: Use for customer replies.\n---\n\n"
    b"# Reply tone\n\nWrite a clear reply with a next step.\n"
)
SUBJECT = SubjectRef("ability_candidate", "cand_demo_001", sha256_digest({"candidate": "demo"}))
BODY = {
    "idempotency_key": "req_demo_001",
    "subject": SUBJECT.to_dict(),
    "policy_id": "structure.v1",
}


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs: int) -> None:
        self.current += timedelta(**kwargs)


class FakeIds:
    def __init__(self) -> None:
        self.count = 0

    def new_id(self) -> str:
        self.count += 1
        return f"id_{self.count:04d}"


class FakeSnapshots:
    def __init__(self, entries: tuple[SnapshotEntry, ...] | None = None) -> None:
        self.entries = entries or (
            SnapshotEntry("skills/reply-tone/SKILL.md", "a" * 64, SKILL),
            SnapshotEntry("scripts/not-read.py", "b" * 64, b"print('ignored')"),
        )
        self.calls = 0

    def open(self, subject: SubjectRef) -> SnapshotView:
        self.calls += 1
        return SnapshotView(subject, subject.digest, self.entries)


class BrokenSnapshots:
    def open(self, subject: SubjectRef) -> SnapshotView:
        raise SnapshotError("DEPENDENCY_UNAVAILABLE", "快照端口未提供", retryable=False)


def make_runtime(tmp_path: Path, snapshots=None):
    store = QualityStore(tmp_path / "quality.sqlite3")
    store.initialize()
    clock = FakeClock()
    ids = FakeIds()
    service = InspectionService(store, clock, ids)
    worker = QualityWorker(store, clock, ids, snapshots or FakeSnapshots())
    return store, clock, ids, service, worker


def test_policy_catalog_and_validation(tmp_path: Path):
    *_, service, _ = make_runtime(tmp_path)
    policies = service.policies({})["items"]
    assert [item["id"] for item in policies] == ["structure.v1", "reviewed_text.v1"]
    with pytest.raises(QualityError) as unknown:
        service.policies({"extra": True})
    assert unknown.value.code == "INVALID_ARGUMENT"
    with pytest.raises(QualityError) as action:
        service.dispatch("delete_everything", {})
    assert action.value.code == "UNKNOWN_ACTION"
    with pytest.raises(QualityError) as policy:
        service.submit({**BODY, "policy_id": "missing.v1"})
    assert policy.value.code == "POLICY_NOT_FOUND"
    with pytest.raises(QualityError) as advisor:
        service.submit({**BODY, "policy_id": "reviewed_text.v1"})
    assert advisor.value.code == "DEPENDENCY_UNAVAILABLE"


def test_submit_idempotency_and_conflict(tmp_path: Path):
    store, _, ids, service, _ = make_runtime(tmp_path)
    first = service.submit(BODY)
    assert first["created"] is True and first["status"] == "queued"
    repeated = service.submit(BODY)
    assert repeated == {**first, "created": False}
    assert ids.count == 2  # 幂等重放仍会生成一次候选 ID，但仓储只保留首条检查。
    with pytest.raises(QualityError) as conflict:
        service.submit(
            {
                **BODY,
                "subject": {**SUBJECT.to_dict(), "id": "cand_other_002"},
            }
        )
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    assert store.get_inspection(str(first["inspection_id"]))["status"] == "queued"


def test_structure_worker_produces_immutable_report_and_expires(tmp_path: Path):
    store, clock, _, service, worker = make_runtime(tmp_path)
    inspection_id = service.submit(BODY)["inspection_id"]
    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "succeeded" and view["verdict"] == "pass"
    assert view["validity"] == "fresh"
    assert view["advisor"] == {"required": False, "status": "not_required", "usage": None}
    report = view["report"]
    assert report["verdict"] == "pass" and report["coverage"]["complete_for_scope"] is True
    assert report["coverage"]["evaluated_members"] == ["skills/reply-tone/SKILL.md"]
    assert report["coverage"]["not_evaluated_members"] == []
    assert report["coverage"]["outside_scope_member_count"] == 1
    assert report["deterministic"]["errors"] == []
    assert [item["code"] for item in report["deterministic"]["warnings"]] == ["K006"]
    assert report["verdict"] == "pass"  # warn 只作提示，不阻断通过。
    before = store.get_report(inspection_id)["report_json"]
    clock.advance(hours=25)
    later = service.get({"inspection_id": inspection_id})
    assert later["validity"] == "expired" and later["verdict"] == "pass"
    assert store.get_report(inspection_id)["report_json"] == before
    assert asyncio.run(worker.run_once()) is False


def test_reject_report_and_list_pagination_filter(tmp_path: Path):
    store, _, _, service, worker = make_runtime(tmp_path)
    broken = b"---\nname: wrong-name\ndescription: Bad.\n---\n\nBody\n"
    snapshots = FakeSnapshots((SnapshotEntry("skills/reply-tone/SKILL.md", "a" * 64, broken),))
    worker.snapshots = snapshots
    ids = [
        service.submit({**BODY, "idempotency_key": f"req_variant_{i:03d}"})["inspection_id"]
        for i in range(3)
    ]
    for _ in ids:
        asyncio.run(worker.run_once())
    page = service.list({"limit": 2})
    assert len(page["items"]) == 2 and page["next_cursor"]
    assert all("report" not in item for item in page["items"])
    next_page = service.list({"limit": 2, "cursor": page["next_cursor"]})
    assert len(next_page["items"]) == 1 and next_page["next_cursor"] is None
    with pytest.raises(QualityError) as cursor:
        service.list({"limit": 2, "cursor": page["next_cursor"], "status": "succeeded"})
    assert cursor.value.code == "INVALID_CURSOR"
    rejected = service.list({"verdict": "reject"})
    assert len(rejected["items"]) == 3 and rejected["items"][0]["validity"] == "fresh"


def test_terminal_cancel_and_queued_cancel(tmp_path: Path):
    store, _, _, service, worker = make_runtime(tmp_path)
    inspection_id = service.submit(BODY)["inspection_id"]
    asyncio.run(worker.run_once())
    with pytest.raises(QualityError) as terminal:
        service.cancel(
            {"inspection_id": inspection_id, "expected_revision": 4, "idempotency_key": "cancel_1"}
        )
    assert terminal.value.code == "ALREADY_TERMINAL"
    second = service.submit({**BODY, "idempotency_key": "req_second_002"})["inspection_id"]
    cancelled = service.cancel(
        {"inspection_id": second, "expected_revision": 1, "idempotency_key": "cancel_2"}
    )
    assert cancelled["status"] == "cancelled"
    again = service.cancel(
        {"inspection_id": second, "expected_revision": 1, "idempotency_key": "cancel_2"}
    )
    assert again["status"] == "cancelled"
    assert asyncio.run(worker.run_once()) is False
    assert store.get_inspection(inspection_id)["status"] == "succeeded"


def test_failed_snapshot_preserves_retryable_error(tmp_path: Path):
    _, _, _, service, worker = make_runtime(tmp_path, BrokenSnapshots())
    inspection_id = service.submit(BODY)["inspection_id"]
    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "failed" and view["report"] is None
    assert view["error"] == {
        "code": "DEPENDENCY_UNAVAILABLE",
        "message": "快照端口未提供",
        "retryable": False,
    }


def test_worker_rejects_digest_mismatch(tmp_path: Path):
    snapshots = FakeSnapshots()
    snapshots.open = lambda subject: replace(  # type: ignore[method-assign]
        SnapshotView(subject, subject.digest, snapshots.entries),
        canonical_digest="sha256:" + "0" * 64,
    )
    _, _, _, service, worker = make_runtime(tmp_path, snapshots)
    inspection_id = service.submit(BODY)["inspection_id"]
    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "failed" and view["error"]["code"] == "SUBJECT_DIGEST_MISMATCH"


def test_cancel_requested_running_blocks_report_write(tmp_path: Path):
    store, clock, _, service, worker = make_runtime(tmp_path)
    inspection_id = service.submit(BODY)["inspection_id"]
    row = store.claim_next(clock.now())
    assert row["status"] == "running"
    requested = service.cancel(
        {"inspection_id": inspection_id, "expected_revision": 2, "idempotency_key": "cancel_3"}
    )
    assert requested["cancel_requested"] is True and requested["status"] == "running"
    assert store.mark_failed(inspection_id, 3, {"code": "X"}, clock.now()) is False
    assert store.get_inspection(inspection_id)["status"] == "running"
    assert store.mark_cancelled(inspection_id, 3, clock.now()) is True
    assert service.get({"inspection_id": inspection_id})["status"] == "cancelled"
