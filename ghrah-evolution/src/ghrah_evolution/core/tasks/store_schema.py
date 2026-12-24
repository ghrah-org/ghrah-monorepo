# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务状态库的 schema、阶段顺序与字段约束。

``TaskStore`` 的建表语句、可更新字段集合和状态校验集中在这里，存储实现
只保留读写流程。错误类型与提示文本与原实现保持一致。
"""

from __future__ import annotations

from ghrah_evolution.core.domain.errors import TaskStateError
from ghrah_evolution.core.domain.models import (
    STATE_STAGES,
    STATE_STATUSES,
    SUBTASK_STATUSES,
    TASK_STATUSES,
)

__all__ = [
    "SCHEMA",
    "SCHEMA_VERSION",
    "STAGE_ORDER",
    "STAGE_RANK",
    "SUBTASK_FIELDS",
    "TASK_FIELDS",
    "check_stage",
    "check_state_status",
    "check_subtask_status",
    "check_task_status",
]

SCHEMA_VERSION = 2
STAGE_ORDER = ("ingest", "analysis", "synthesis", "aggregate", "evaluation")
STAGE_RANK = {stage: index for index, stage in enumerate(STAGE_ORDER)}

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  running_since TEXT,
  result_version TEXT,
  error_code TEXT,
  error_detail TEXT,
  revision INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS task_context (
  task_id TEXT PRIMARY KEY,
  schema_version INTEGER NOT NULL,
  context_json TEXT NOT NULL,
  context_sha256 TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS subtasks (
  task_id TEXT NOT NULL,
  member_key TEXT NOT NULL,
  member_type TEXT NOT NULL,
  member_sha256 TEXT NOT NULL,
  status TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (task_id, member_key),
  FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_state (
  task_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  status TEXT NOT NULL,
  revision INTEGER NOT NULL,
  schema_version INTEGER NOT NULL,
  payload_json TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (task_id, stage),
  FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_subtasks_task ON subtasks(task_id);
CREATE INDEX IF NOT EXISTS idx_subtasks_member ON subtasks(member_key);
CREATE INDEX IF NOT EXISTS idx_task_state_task ON task_state(task_id);
CREATE INDEX IF NOT EXISTS idx_task_state_stage_status ON task_state(stage, status);
"""

TASK_FIELDS = frozenset(
    {
        "status",
        "started_at",
        "finished_at",
        "running_since",
        "result_version",
        "error_code",
        "error_detail",
    }
)
SUBTASK_FIELDS = frozenset({"status", "attempts", "last_error"})


def check_task_status(status: str) -> None:
    """校验任务状态属于领域模型允许的取值，否则抛 ``TaskStateError``。"""
    if status not in TASK_STATUSES:
        raise TaskStateError(f"未知任务状态: {status}")


def check_subtask_status(status: str) -> None:
    """校验子任务状态属于领域模型允许的取值，否则抛 ``TaskStateError``。"""
    if status not in SUBTASK_STATUSES:
        raise TaskStateError(f"未知子任务状态: {status}")


def check_stage(stage: str) -> None:
    """校验阶段属于固定阶段顺序，否则抛 ``TaskStateError``。"""
    if stage not in STATE_STAGES:
        raise TaskStateError(f"未知阶段: {stage}")


def check_state_status(status: str) -> None:
    """校验阶段状态属于领域模型允许的取值，否则抛 ``TaskStateError``。"""
    if status not in STATE_STATUSES:
        raise TaskStateError(f"未知阶段状态: {status}")
