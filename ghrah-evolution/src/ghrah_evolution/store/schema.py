# ruff: noqa: E501
"""自进化独立 SQLite 的快照模式；所有 JSON 列由存储层负责规范编码。"""

from __future__ import annotations

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
    source_json TEXT NOT NULL, target_json TEXT NOT NULL,
    policy_id TEXT NOT NULL, policy_version INTEGER NOT NULL, policy_digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed','cancelled')),
    stage TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0, error_json TEXT,
    generation_json TEXT, evidence_digest TEXT, model_call_id TEXT,
    revision INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    started_at TEXT, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_runs_history ON runs(created_at DESC,id DESC);
CREATE TABLE IF NOT EXISTS run_events (
    run_id TEXT NOT NULL REFERENCES runs(id), seq INTEGER NOT NULL, type TEXT NOT NULL,
    payload_json TEXT, created_at TEXT NOT NULL, PRIMARY KEY(run_id,seq)
);
CREATE TABLE IF NOT EXISTS evidence_snapshots (
    run_id TEXT PRIMARY KEY REFERENCES runs(id),
    status TEXT NOT NULL CHECK(status IN ('building','complete')),
    source_json TEXT NOT NULL, digest TEXT, item_count INTEGER NOT NULL DEFAULT 0,
    redactions_json TEXT NOT NULL DEFAULT '{}', omitted_count INTEGER NOT NULL DEFAULT 0,
    next_cursor TEXT, raw_bytes INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS evidence_items (
    run_id TEXT NOT NULL REFERENCES evidence_snapshots(run_id), seq INTEGER NOT NULL,
    kind TEXT NOT NULL, turn_id TEXT NOT NULL, payload_json TEXT NOT NULL,
    PRIMARY KEY(run_id,seq)
);
CREATE TABLE IF NOT EXISTS experience_units (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), ordinal INTEGER NOT NULL,
    kind TEXT NOT NULL, target_member TEXT, payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(run_id,ordinal)
);
CREATE TABLE IF NOT EXISTS candidates (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), ordinal INTEGER NOT NULL,
    generator TEXT NOT NULL, target_member TEXT NOT NULL, baseline_version_id TEXT NOT NULL,
    baseline_digest TEXT NOT NULL, draft_json TEXT NOT NULL, diagnosis TEXT NOT NULL,
    evidence_seqs_json TEXT NOT NULL, diff_json TEXT, patched_sha256 TEXT,
    stage_state TEXT NOT NULL CHECK(stage_state IN ('draft','staging','staged','stage_failed','invalid')),
    invalid_reason TEXT, core_candidate_id TEXT, core_candidate_digest TEXT,
    core_changed_paths_json TEXT, stage_error_json TEXT,
    revision INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(run_id,ordinal)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_candidates_core ON candidates(core_candidate_id)
    WHERE core_candidate_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS assessments (
    id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES candidates(id), seq INTEGER NOT NULL,
    submit_key TEXT NOT NULL UNIQUE, inspection_id TEXT, status TEXT NOT NULL CHECK(status IN
    ('submitting','pending','passed','rejected','inconclusive','failed')),
    policy_id TEXT, policy_version INTEGER, policy_digest TEXT, report_id TEXT, report_digest TEXT,
    report_json TEXT, report_created_at TEXT, expires_at TEXT, error_code TEXT, error_message TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT, UNIQUE(candidate_id,seq)
);
CREATE TABLE IF NOT EXISTS gates (
    id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES candidates(id),
    assessment_id TEXT REFERENCES assessments(id), seq INTEGER NOT NULL, digest TEXT NOT NULL,
    eligible INTEGER NOT NULL CHECK(eligible IN (0,1)),
    evaluation_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(candidate_id,seq)
);
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES candidates(id),
    gate_id TEXT NOT NULL REFERENCES gates(id), decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
    reviewer_principal TEXT NOT NULL, note TEXT, idempotency_key TEXT NOT NULL UNIQUE,
    request_digest TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(candidate_id,gate_id)
);
CREATE TABLE IF NOT EXISTS publication_requests (
    id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES candidates(id), gate_id TEXT NOT NULL REFERENCES gates(id),
    review_id TEXT NOT NULL REFERENCES reviews(id), idempotency_key TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
    promote_key TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('queued','sending','published','failed')),
    promote_id TEXT, version_id TEXT, version_label TEXT, error_json TEXT, attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, sent_at TEXT, finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_publication_live ON publication_requests(promote_key)
    WHERE status IN ('queued','sending','published');
CREATE TABLE IF NOT EXISTS model_invocations (
    run_id TEXT PRIMARY KEY REFERENCES runs(id), client_request_key TEXT NOT NULL UNIQUE,
    request_digest TEXT NOT NULL, request_json TEXT NOT NULL, invocation_id TEXT,
    status TEXT NOT NULL CHECK(status IN ('pending','submitted','succeeded','failed','cancelled')),
    output_json TEXT, usage_json TEXT, error_json TEXT, next_poll_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS upload_checkpoints (
    candidate_id TEXT PRIMARY KEY REFERENCES candidates(id), upload_id TEXT,
    next_offset INTEGER NOT NULL DEFAULT 0, archive_bytes INTEGER, archive_sha256 TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS command_idempotency (
    scope TEXT NOT NULL, idempotency_key TEXT NOT NULL, request_digest TEXT NOT NULL,
    response_json TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(scope,idempotency_key)
);
"""
