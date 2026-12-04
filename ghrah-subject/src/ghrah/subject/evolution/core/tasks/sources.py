# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""多来源任务快照的读取辅助。

历史任务只有一个 ``source``；跨 project 任务新增 ``sources`` 和
``pool.refs[].source_db``。这里统一两种格式，避免各阶段重复分支判断。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import TaskStateError

__all__ = ["source_for_ref", "grouped_pool_refs", "task_sources"]


def _key(path: str | Path) -> str:
    return str(Path(path).expanduser().resolve())


def task_sources(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """返回任务的全部来源快照；旧任务回退到单个 ``source``。"""
    raw = snapshot.get("sources")
    if isinstance(raw, list) and raw:
        return [item for item in raw if isinstance(item, dict) and item.get("path")]
    source = snapshot.get("source")
    if isinstance(source, dict) and source.get("path"):
        return [source]
    raise TaskStateError("任务快照缺少来源库")


def grouped_pool_refs(
    snapshot: dict[str, Any],
) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """按来源库分组 pool refs；跨来源任务每条 ref 必须带 source_db。"""
    sources = task_sources(snapshot)
    by_path: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {
        _key(str(source["path"])): (source, []) for source in sources
    }
    default = next(iter(by_path.values()))
    for ref in (snapshot.get("pool") or {}).get("refs", []):
        raw = ref.get("source_db") if isinstance(ref, dict) else None
        group = by_path.get(_key(str(raw))) if raw else default
        if group is None:
            raise TaskStateError(f"轨迹引用了未知来源库: {raw}")
        group[1].append(ref)
    return [(source, refs) for source, refs in by_path.values() if refs]


def source_for_ref(snapshot: dict[str, Any], ref: dict[str, Any]) -> dict[str, Any]:
    """返回单条轨迹 ref 对应的来源快照。"""
    raw = ref.get("source_db")
    if raw:
        wanted = _key(str(raw))
        for source in task_sources(snapshot):
            if _key(str(source["path"])) == wanted:
                return source
        raise TaskStateError(f"轨迹引用了未知来源库: {raw}")
    return task_sources(snapshot)[0]
