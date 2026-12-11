# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""标签事件：只追加事件流、投影与任务快照。

``label_events/<traj_id>.jsonl`` 是权威；投影结果可随时重建。任务创建时把
``traj_id`` 的当前投影摘要冻结到 ``label_snapshot.json``，之后的新事件只影响
新任务。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import LabelError

__all__ = [
    "append_label_event",
    "label_snapshot",
    "label_version",
    "project_label",
    "project_outcome",
]

# 事件来源：人工/下游/用户/规则/模型都可能是标签证据的来源。
_EVENT_SOURCES = frozenset({"verifier", "human", "downstream", "user", "rule", "judge"})
# label：新增/覆盖标签；label_retracted：撤回最近标签；evidence：只追加证据，
# 不直接改标签，等后续 label 事件引用。
_EVENT_KINDS = frozenset({"label", "label_retracted", "evidence"})
_LABEL_FIELDS = ("status", "basis", "confidence", "failure_mode")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _event_path(label_root: Path, traj_id: str) -> Path:
    if not traj_id or "/" in traj_id or "\\" in traj_id or traj_id in {".", ".."}:
        raise LabelError(f"非法 traj_id: {traj_id!r}")
    return label_root / f"{traj_id}.jsonl"


def _validate_event(event: dict[str, Any]) -> None:
    """写入前校验事件结构；坏事件宁可拒绝，也不要污染投影。"""
    required = ("event_id", "traj_id", "at", "source", "kind", "evidence")
    missing = [key for key in required if key not in event]
    if missing:
        raise LabelError(f"标签事件缺少字段: {', '.join(missing)}")
    if event["source"] not in _EVENT_SOURCES:
        raise LabelError(f"未知 source: {event['source']}")
    if event["kind"] not in _EVENT_KINDS:
        raise LabelError(f"未知 kind: {event['kind']}")
    if not isinstance(event["evidence"], dict):
        raise LabelError("evidence 必须是对象")
    if event["kind"] == "label":
        label = event.get("label")
        if not isinstance(label, dict):
            raise LabelError("kind=label 必须带 label")
        if any(field not in label for field in _LABEL_FIELDS):
            raise LabelError("label 缺少 status/basis/confidence/failure_mode")
        if label["status"] not in {"pass", "fail", "unknown"}:
            raise LabelError(f"未知 label.status: {label['status']}")


def append_label_event(label_root: str | Path, event: dict[str, Any]) -> Path:
    """追加一个事件；只追加、不改写，返回事件文件路径。"""
    _validate_event(event)
    root = Path(label_root)
    root.mkdir(parents=True, exist_ok=True)
    path = _event_path(root, str(event["traj_id"]))
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, sort_keys=False) + "\n")
    return path


def _read_events(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LabelError(f"标签事件不是合法 JSON: {path}") from exc
            if isinstance(value, dict):
                events.append(value)
    return events


def label_version(label_root: str | Path, traj_id: str) -> str:
    """事件列表的版本摘要；事件顺序即文件顺序。"""
    events = _read_events(_event_path(Path(label_root), traj_id))
    return _digest(events)


def _project(events: list[dict[str, Any]]) -> dict[str, Any]:
    """按事件时间（`at`，同时间按文件顺序）投影出当前标签。"""
    # 顺序必须稳定：同一毫秒内的多个事件按写入顺序决定谁覆盖谁。
    ordered = sorted(enumerate(events), key=lambda pair: (str(pair[1].get("at", "")), pair[0]))
    latest: dict[str, Any] | None = None
    for _, event in ordered:
        kind = event.get("kind")
        if kind == "label":
            latest = event
        elif kind == "label_retracted":
            # 撤回不是删除历史，而是让投影回到 unknown；历史事件仍保留可审计。
            latest = None
        # evidence 事件只做证据留存，不单独改变标签，等 label 事件引用。
    if latest is None:
        return {
            "status": "unknown",
            "basis": "none",
            "confidence": "low",
            "failure_mode": None,
            "state": "provisional",
            "conflict": False,
            "evidence": [],
        }
    label = latest["label"]
    return {
        "status": label["status"],
        "basis": label["basis"],
        "confidence": label["confidence"],
        "failure_mode": label.get("failure_mode"),
        "state": "provisional",
        "conflict": False,
        "evidence": [latest.get("evidence", {})],
    }


def project_label(label_root: str | Path, traj_id: str) -> dict[str, Any]:
    """按 `at` 取最新 label；retracted 回退为 unknown。"""
    events = _read_events(_event_path(Path(label_root), traj_id))
    return _project(events)


# 旧装配层仍可能按 outcome 名字读取投影；保留只读别名，不改变事件语义。
project_outcome = project_label


def label_snapshot(
    label_root: str | Path,
    *,
    as_of: str,
    traj_ids: tuple[str, ...] | list[str],
) -> dict[str, Any]:
    """构造标签快照；``sha256`` 只覆盖 entries。

    快照用于把任务开始时的标签状态冻结下来：任务运行期间新增的标签事件不会
    改变本次任务的分析输入，只会进入下一次任务。
    """
    root = Path(label_root)
    entries: list[dict[str, Any]] = []
    for traj_id in sorted(set(traj_ids)):
        label = project_label(root, traj_id)
        entries.append(
            {
                "traj_id": traj_id,
                "label_version": label_version(root, traj_id),
                "label_digest": _digest(label),
            }
        )
    return {
        "as_of": as_of,
        "sha256": _digest(entries),
        "count": len(entries),
        "entries": entries,
    }
