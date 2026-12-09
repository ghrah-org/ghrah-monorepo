# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""演化模块的最小 CLI。

只暴露状态查看与会话库检查；阶段逻辑统一由 ``run_task_end_to_end`` 编排。
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.api import inspect_source
from ghrah.subject.evolution.core.tasks.store import TaskStore

__all__ = ["main"]


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False))


def _status(args: argparse.Namespace) -> int:
    with TaskStore(Path(args.root) / "evolution.db") as store:
        bundle = store.get_task_bundle(args.task_id)
    _print(
        {
            "task": asdict(bundle.task),
            "context": bundle.context.context,
            "subtasks": [asdict(subtask) for subtask in bundle.subtasks],
            "stages": [
                {
                    "stage": state.stage,
                    "status": state.status,
                    "revision": state.revision,
                    "updated_at": state.updated_at,
                }
                for state in bundle.states
            ],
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ghrah-evolution")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="查看任务、上下文、子任务与阶段")
    status.add_argument("--root", required=True)
    status.add_argument("--task-id", required=True)
    status.set_defaults(run=_status)

    inspect = sub.add_parser("inspect", help="检查会话库")
    inspect.add_argument("--source", required=True)
    inspect.set_defaults(run=_inspect)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口；成功返回 0。"""
    args = _parser().parse_args(argv)
    return int(args.run(args))
