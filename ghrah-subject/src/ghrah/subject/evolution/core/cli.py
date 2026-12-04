# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""演化模块的最小 CLI。

只暴露已有函数：不在这里复制轨迹/目标识别/成员/补丁逻辑。需要真实模型时，
由宿主注入端口；CLI 默认使用确定性替身，明确产出空分析或 manual_review。
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.api import inspect_source
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.domain.ports import StaticMemberJudge, StaticPatchJudge
from ghrah.subject.evolution.core.members.analysis import run_member_subtask
from ghrah.subject.evolution.core.patches.synthesis import run_member_synthesis
from ghrah.subject.evolution.core.release.adoption import adopt_task, rollback_task
from ghrah.subject.evolution.core.release.aggregate import aggregate_task
from ghrah.subject.evolution.core.release.evaluation import evaluate_task
from ghrah.subject.evolution.core.tasks.store import TaskStore

__all__ = ["main"]


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False))


def _status(args: argparse.Namespace) -> int:
    layout = TaskLayout(Path(args.root) / args.task_id)
    with TaskStore(layout.task_db) as store:
        task = store.get_task(args.task_id)
        subtasks = store.list_subtasks(args.task_id)
    _print(
        {
            "task": asdict(task),
            "subtasks": [asdict(subtask) for subtask in subtasks],
        }
    )
    return 0


def _inspect(args: argparse.Namespace) -> int:
    info = inspect_source(args.source)
    _print(
        {
            "context_schema_version": info.context_schema_version,
            "ability_tree_schema_version": info.ability_tree_schema_version,
            "sessions": info.session_count,
            "nodes": info.node_count,
        }
    )
    return 0


def _member(args: argparse.Namespace) -> int:
    result = run_member_subtask(
        args.task_id,
        root=args.root,
        member_key=args.member_key,
        judge=StaticMemberJudge(),
    )
    _print(result)
    return 0


def _synthesize(args: argparse.Namespace) -> int:
    result = run_member_synthesis(
        args.task_id,
        root=args.root,
        member_key=args.member_key,
        judge=StaticPatchJudge(),
    )
    _print(
        {
            "member_key": result["member_key"],
            "patch_changes": result["patch_changes"],
            "rejected": result["rejected"],
        }
    )
    return 0


def _aggregate(args: argparse.Namespace) -> int:
    _print(aggregate_task(args.task_id, root=args.root, bump=args.bump))
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    _print(
        evaluate_task(
            args.task_id,
            root=args.root,
            baseline_model=args.baseline_model,
            used_model=args.used_model,
        )
    )
    return 0


def _adopt(args: argparse.Namespace) -> int:
    _print(adopt_task(args.task_id, root=args.root, install_root=args.install_root))
    return 0


def _rollback(args: argparse.Namespace) -> int:
    _print(rollback_task(args.task_id, root=args.root, install_root=args.install_root))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ghrah-evolution")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="查看任务与子任务")
    status.add_argument("--root", required=True)
    status.add_argument("--task-id", required=True)
    status.set_defaults(run=_status)

    inspect = sub.add_parser("inspect", help="检查会话库")
    inspect.add_argument("--source", required=True)
    inspect.set_defaults(run=_inspect)

    member = sub.add_parser("member", help="执行成员分析（确定性空端口）")
    member.add_argument("--root", required=True)
    member.add_argument("--task-id", required=True)
    member.add_argument("--member-key", required=True)
    member.set_defaults(run=_member)

    synthesize = sub.add_parser("synthesize", help="执行补丁合成（确定性空端口）")
    synthesize.add_argument("--root", required=True)
    synthesize.add_argument("--task-id", required=True)
    synthesize.add_argument("--member-key", required=True)
    synthesize.set_defaults(run=_synthesize)

    aggregate = sub.add_parser("aggregate", help="生成候选版本")
    aggregate.add_argument("--root", required=True)
    aggregate.add_argument("--task-id", required=True)
    aggregate.add_argument("--bump", choices=("patch", "minor", "major"), default="patch")
    aggregate.set_defaults(run=_aggregate)

    evaluate = sub.add_parser("evaluate", help="生成评测产物")
    evaluate.add_argument("--root", required=True)
    evaluate.add_argument("--task-id", required=True)
    evaluate.add_argument("--baseline-model", default="unknown")
    evaluate.add_argument("--used-model", default="unknown")
    evaluate.set_defaults(run=_evaluate)

    adopt = sub.add_parser("adopt", help="采纳候选版本")
    adopt.add_argument("--root", required=True)
    adopt.add_argument("--task-id", required=True)
    adopt.add_argument("--install-root", required=True)
    adopt.set_defaults(run=_adopt)

    rollback = sub.add_parser("rollback", help="回退已采纳版本")
    rollback.add_argument("--root", required=True)
    rollback.add_argument("--task-id", required=True)
    rollback.add_argument("--install-root", required=True)
    rollback.set_defaults(run=_rollback)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口；成功返回 0。"""
    args = _parser().parse_args(argv)
    return int(args.run(args))
