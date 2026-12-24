"""质检 SQLite v1 迁移定义。"""

from __future__ import annotations

MIGRATION_VERSION = 1

SCHEMA_VERSION = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY
);
"""

DDL = (
    """
    CREATE TABLE IF NOT EXISTS inspections (
      id TEXT PRIMARY KEY,
      idempotency_key TEXT NOT NULL UNIQUE,
      request_digest TEXT NOT NULL,
      subject_kind TEXT NOT NULL CHECK(subject_kind IN ('ability_candidate','ability_version')),
      subject_id TEXT NOT NULL,
      subject_digest TEXT NOT NULL,
      policy_id TEXT NOT NULL,
      policy_version INTEGER NOT NULL,
      policy_digest TEXT NOT NULL,
      rules_digest TEXT NOT NULL,
      status TEXT NOT NULL CHECK(status IN ('queued','running','failed','cancelled','succeeded')),
      stage TEXT NOT NULL,
      verdict TEXT CHECK(verdict IS NULL OR verdict IN ('pass','reject','inconclusive')),
      cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0,1)),
      error_json TEXT,
      revision INTEGER NOT NULL DEFAULT 1,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      started_at TEXT, finished_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_inspections_history ON inspections(created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_inspections_claim ON inspections(status, updated_at)",
    """
    CREATE TABLE IF NOT EXISTS reports (
      id TEXT PRIMARY KEY,
      inspection_id TEXT NOT NULL UNIQUE REFERENCES inspections(id),
      verdict TEXT NOT NULL CHECK(verdict IN ('pass','reject','inconclusive')),
      report_digest TEXT NOT NULL,
      report_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      expires_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS advisor_jobs (
      inspection_id TEXT PRIMARY KEY REFERENCES inspections(id),
      submit_key TEXT NOT NULL UNIQUE,
      request_digest TEXT NOT NULL,
      request_json TEXT NOT NULL,
      invocation_id TEXT,
      status TEXT NOT NULL CHECK(
        status IN ('pending_submit','submitted','succeeded','failed','cancelled')
      ),
      output_json TEXT,
      usage_json TEXT,
      error_code TEXT,
      attempts INTEGER NOT NULL DEFAULT 0,
      next_poll_at TEXT,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inspection_events (
      inspection_id TEXT NOT NULL REFERENCES inspections(id),
      seq INTEGER NOT NULL,
      type TEXT NOT NULL,
      payload_json TEXT,
      created_at TEXT NOT NULL,
      PRIMARY KEY(inspection_id, seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cancel_requests (
      idempotency_key TEXT PRIMARY KEY,
      inspection_id TEXT NOT NULL REFERENCES inspections(id),
      request_digest TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
)
