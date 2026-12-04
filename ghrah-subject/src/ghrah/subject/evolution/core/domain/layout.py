# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务目录布局。

所有路径由 ``TaskLayout`` 统一给出，阶段代码不自行拼目录。布局一旦创建即视为
任务工作区；``ensure`` 只建目录，不写业务内容。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ghrah.subject.evolution.core.domain.errors import LayoutError

__all__ = ["TaskLayout"]


@dataclass(frozen=True, slots=True)
class TaskLayout:
    """一个演化任务的目录视图。"""

    root: Path

    def __post_init__(self) -> None:
        if not self.root.is_absolute():
            object.__setattr__(self, "root", self.root.resolve())

    @property
    def task_json(self) -> Path:
        return self.root / "task.json"

    @property
    def task_db(self) -> Path:
        return self.root / "evolution.db"

    @property
    def ingest(self) -> Path:
        return self.root / "ingest"

    @property
    def trajectories(self) -> Path:
        return self.root / "trajectories"

    @property
    def outcomes(self) -> Path:
        return self.ingest / "outcomes"

    @property
    def relevance_jsonl(self) -> Path:
        return self.ingest / "relevance.jsonl"

    @property
    def excluded_jsonl(self) -> Path:
        return self.ingest / "excluded.jsonl"

    @property
    def goal_report(self) -> Path:
        return self.ingest / "goal_report.json"

    @property
    def participation_json(self) -> Path:
        return self.ingest / "participation.json"

    @property
    def eval_split_json(self) -> Path:
        return self.ingest / "eval_split.json"

    @property
    def label_snapshot_json(self) -> Path:
        return self.ingest / "label_snapshot.json"

    @property
    def members(self) -> Path:
        return self.root / "members"

    @property
    def pending(self) -> Path:
        return self.root / "pending"

    @property
    def candidate(self) -> Path:
        return self.root / "candidate"

    @property
    def delta_yaml(self) -> Path:
        return self.root / "delta.yaml"

    @property
    def evaluation_yaml(self) -> Path:
        return self.root / "evaluation.yaml"

    def ensure(self) -> TaskLayout:
        """创建任务所需目录；已存在不报错。"""
        if self.root.exists() and not self.root.is_dir():
            raise LayoutError(f"任务根不是目录: {self.root}")
        for path in (
            self.root,
            self.ingest,
            self.outcomes,
            self.trajectories,
            self.members,
            self.pending,
        ):
            path.mkdir(parents=True, exist_ok=True)
        return self

    def member_dir(self, member_key: str) -> Path:
        """成员工作目录；拒绝路径分隔符，避免越出 members/。"""
        if not member_key or "/" in member_key or "\\" in member_key or member_key in {".", ".."}:
            raise LayoutError(f"非法成员键: {member_key!r}")
        return self.members / member_key
