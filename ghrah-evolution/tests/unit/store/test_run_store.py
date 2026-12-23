"""运行的幂等入队、协作式取消、证据快照与终态 CAS。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ghrah_evolution.domain.models import EvolutionError
from ghrah_evolution.store import EvolutionStore, RunCancelledError

TARGET = {
    "kind": "ability_version",
    "id": "ver-1",
    "digest": "sha256:" + "a" * 64,
    "member": "skills/demo/SKILL.md",
}
SOURCE = {
    "project_id": "p1",
    "agent_id": "a1",
    "branch_id": "b1",
    "execution_generation": 1,
    "through_turn_id": "t1",
}


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.value += timedelta(seconds=1)
        return self.value


def submit(store: EvolutionStore, run_id: str = "run-1", key: str = "key-00001") -> dict:
    return store.submit_run(
        run_id=run_id,
        source=SOURCE,
        target=TARGET,
        policy_id="deterministic.v1",
        idempotency_key=key,
    )


def test_submit_is_idempotent_and_conflicting_payload_rejected(tmp_path: Path) -> None:
    store = EvolutionStore(tmp_path / "evo.db", clock=Clock())
    first = submit(store)
    assert first["status"] == "queued" and first["stage"] == "queued"
    replay = store.submit_run(
        run_id="run-other",
        source=SOURCE,
        target=TARGET,
        policy_id="deterministic.v1",
        idempotency_key="key-00001",
    )
    assert replay["id"] == "run-1"
    with pytest.raises(EvolutionError) as excinfo:
        store.submit_run(
            run_id="run-other",
            source=SOURCE,
            target=TARGET,
            policy_id="assisted.v1",
            idempotency_key="key-00001",
        )
    assert excinfo.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(EvolutionError) as unknown:
        store.submit_run(
            run_id="run-3",
            source=SOURCE,
            target=TARGET,
            policy_id="not-a-policy",
            idempotency_key="key-00003",
        )
    assert unknown.value.code == "POLICY_NOT_FOUND"


def test_list_paginates_filters_and_counts_candidates(tmp_path: Path) -> None:
    store = EvolutionStore(tmp_path / "evo.db", clock=Clock())
    submit(store, "run-1", "key-00001")
    submit(store, "run-2", "key-00002")
    page = store.list_runs(limit=1)
    assert len(page["items"]) == 1 and page["next_cursor"] == "1"
    second = store.list_runs(limit=1, cursor=page["next_cursor"])
    assert second["items"][0]["id"] != page["items"][0]["id"]
    assert second["next_cursor"] is None
    assert store.list_runs(target_id="other")["items"] == []
    assert len(store.list_runs(target_id="ver-1", policy_id="deterministic.v1")["items"]) == 2
    assert store.list_runs(status="completed")["items"] == []


def test_queued_cancel_is_terminal_and_worker_cannot_claim(tmp_path: Path) -> None:
    store = EvolutionStore(tmp_path / "evo.db", clock=Clock())
    run = submit(store)
    cancelled = store.cancel_run(
        run_id="run-1", expected_revision=run["revision"], idempotency_key="cancel-00001"
    )
    assert cancelled["status"] == "cancelled" and cancelled["revision"] == 2
    replay = store.cancel_run(run_id="run-1", expected_revision=1, idempotency_key="cancel-00001")
    assert replay["revision"] == 2
    with pytest.raises(EvolutionError) as excinfo:
        store.cancel_run(run_id="run-1", expected_revision=2, idempotency_key="cancel-00002")
    assert excinfo.value.code == "ALREADY_TERMINAL"
    assert store.claim_run() is None


def test_running_cancel_requires_revision_and_blocks_evidence(tmp_path: Path) -> None:
    store = EvolutionStore(tmp_path / "evo.db", clock=Clock())
    submit(store)
    claimed = store.claim_run()
    assert claimed is not None and claimed["status"] == "running" and claimed["stage"] == "evidence"
    with pytest.raises(EvolutionError) as stale:
        store.cancel_run(run_id="run-1", expected_revision=1, idempotency_key="cancel-00002")
    assert stale.value.code == "REVISION_CONFLICT"
    stop = store.cancel_run(run_id="run-1", expected_revision=2, idempotency_key="cancel-00003")
    assert (
        stop["status"] == "running"
        and stop["cancel_requested"] is True
        and stop["stage"] == "cancelling"
    )
    with pytest.raises(RunCancelledError):
        store.save_evidence(
            "run-1", items=[{"seq": 1, "kind": "message"}], redactions={}, omitted_count=0
        )
    finished = store.finish_run("run-1", status="cancelled", stage="evidence")
    assert finished["status"] == "cancelled" and finished["finished_at"] is not None


def test_evidence_snapshot_is_redacted_payload_and_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "evo.db"
    store = EvolutionStore(path, clock=Clock())
    submit(store)
    store.claim_run()
    items = [{"seq": 1, "kind": "message", "turn_id": "t1", "text": "[REDACTED:bearer_token]"}]
    run = store.save_evidence("run-1", items=items, redactions={"bearer_token": 1}, omitted_count=0)
    assert run["stage"] == "extracting" and run["evidence_digest"].startswith("sha256:")
    reopened = EvolutionStore(path, clock=Clock())
    loaded = reopened.get_run("run-1")
    assert loaded["evidence_digest"] == run["evidence_digest"]
    assert reopened.claim_run() is None
    with pytest.raises(EvolutionError) as duplicate:
        reopened.save_evidence("run-1", items=items, redactions={}, omitted_count=0)
    assert duplicate.value.code == "RUN_NOT_ACTIVE"


def test_finish_is_monotonic_and_unknown_run_errors(tmp_path: Path) -> None:
    store = EvolutionStore(tmp_path / "evo.db", clock=Clock())
    submit(store)
    store.claim_run()
    completed = store.finish_run("run-1", status="completed", stage="finalizing")
    again = store.finish_run("run-1", status="failed", stage="evidence", error={"code": "X"})
    assert again["status"] == "completed" and completed["finished_at"] == again["finished_at"]
    with pytest.raises(EvolutionError) as excinfo:
        store.get_run("missing")
    assert excinfo.value.code == "RUN_NOT_FOUND"
