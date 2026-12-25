# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""把 Subject 轨迹接口返回的链事件落成自进化可读的会话 sqlite 快照。

自进化的会话读取器只认 ``sessions``/``branches``/``nodes`` 三张表，这里负责把
接口形态的链事件（kind + turn 详情）转换为该 schema，转换过程不改动读取管线。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

__all__ = [
    "SNAPSHOT_SCHEMA",
    "build_rows",
    "now_iso",
    "snapshot_directory",
    "snapshot_path",
    "write_snapshot",
]

TEXT_LIMIT = 4000


def snapshot_directory(root: Path) -> Path:
    """轨迹快照目录。"""
    return root / "trajectories"


SNAPSHOT_SCHEMA = """
CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY,
    agent_name TEXT NOT NULL,
    name TEXT,
    root_node_id TEXT,
    active_branch_id TEXT,
    lifecycle TEXT,
    origin_agent_name TEXT,
    origin_session_id TEXT,
    origin_node_id TEXT,
    system_prompt TEXT,
    created_at TEXT,
    updated_at TEXT,
    metadata TEXT
);
CREATE TABLE branches (
    branch_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    name TEXT,
    head_node_id TEXT,
    lifecycle TEXT,
    parent_branch_id TEXT,
    fork_point_node_id TEXT,
    created_at TEXT,
    metadata TEXT
);
CREATE TABLE nodes (
    id TEXT PRIMARY KEY,
    parent_id TEXT,
    agent_name TEXT NOT NULL,
    session_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    iteration INTEGER NOT NULL,
    created_on_branch_id TEXT NOT NULL,
    is_snapshot INTEGER NOT NULL,
    ability_names TEXT NOT NULL,
    agent_state TEXT NOT NULL,
    messages_delta TEXT NOT NULL,
    messages_snapshot TEXT,
    action_results TEXT NOT NULL,
    metadata TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    """当前 UTC 时间，ISO 8601 带 Z 后缀。"""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _digest(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _parse_output(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _message(role: str, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"role": role, "content_blocks": blocks}


def _text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text[:TEXT_LIMIT]}


def _step_output(turn: dict[str, Any], node_id: str) -> Any:
    steps = turn.get("steps")
    if not isinstance(steps, list):
        return None
    for step in steps:
        if isinstance(step, dict) and str(step.get("node_id") or "") == node_id:
            return step.get("output")
    return None


def _event_messages(
    kind: str,
    event: dict[str, Any],
    turn: dict[str, Any],
) -> list[dict[str, Any]]:
    if kind == "turn_started":
        text = str(turn.get("text") or "")
        return [_message("user", [_text_block(text)])] if text else []
    if kind == "tool_requested":
        return [
            _message(
                "ai",
                [
                    {
                        "type": "tool_call",
                        "id": str(event.get("call_id") or ""),
                        "name": str(event.get("tool_name") or ""),
                        "arguments": {},
                    }
                ],
            )
        ]
    if kind == "tool_returned":
        return [
            _message(
                "tool",
                [
                    {
                        "type": "tool_result",
                        "tool_call_id": str(event.get("call_id") or ""),
                        "name": str(event.get("tool_name") or ""),
                        "content": _parse_output(
                            _step_output(turn, str(event.get("node_id") or ""))
                        ),
                        "success": event.get("error_code") is None,
                    }
                ],
            )
        ]
    if kind in {"turn_completed", "model_replied"}:
        reply = turn.get("reply") if isinstance(turn.get("reply"), dict) else {}
        text = str(reply.get("text") or "")
        return [_message("ai", [_text_block(text)])] if text else []
    return []


def build_rows(
    session_id: str,
    events: list[dict[str, Any]],
    turns: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """把按 sequence 升序的链事件转换为 nodes 行。"""
    rows: list[dict[str, Any]] = []
    for sequence, event in enumerate(events, start=1):
        kind = str(event.get("kind") or "")
        turn_id = str(event.get("turn_id") or "")
        messages = _event_messages(kind, event, turns.get(turn_id, {}))
        snapshot = _json(messages) if kind == "turn_started" else None
        rows.append(
            {
                "id": f"{_digest(session_id)}-{sequence:04d}",
                "session_id": session_id,
                "created_on_branch_id": str(event.get("branch_id") or ""),
                "iteration": sequence,
                "timestamp": str(event.get("recorded_at") or now_iso()),
                "messages_delta": _json(messages),
                "messages_snapshot": snapshot,
                "action_results": _json({}),
                "metadata": _json({"turn_id": turn_id, "kind": kind}),
                "is_snapshot": 1 if kind == "turn_started" else 0,
                "parent_id": event.get("parent_node_id"),
                "ability_names": _json([]),
            }
        )
    return rows


def snapshot_path(directory: Path, session_id: str) -> Path:
    """快照路径；每次任务独立命名，避免与并发任务共用文件。"""
    return directory / f"{_digest(session_id)}-{uuid4().hex[:8]}.sqlite3"


def write_snapshot(
    path: Path,
    *,
    session_id: str,
    agent_name: str,
    title: str,
    branch: dict[str, Any],
    branch_id: str,
    rows: list[dict[str, Any]],
    started: str,
    updated: str,
) -> None:
    """写出一份自进化会话库。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SNAPSHOT_SCHEMA)
        connection.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                agent_name,
                title,
                rows[0]["id"],
                branch_id,
                "completed",
                None,
                None,
                None,
                None,
                started,
                updated,
                _json({}),
            ),
        )
        connection.execute(
            "INSERT INTO branches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                branch_id,
                session_id,
                str(branch.get("name") or "main"),
                branch.get("head_node_id"),
                "completed",
                None,
                None,
                started,
                _json({}),
            ),
        )
        connection.executemany(
            "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    row["id"],
                    row["parent_id"],
                    agent_name,
                    row["session_id"],
                    row["timestamp"],
                    row["iteration"],
                    row["created_on_branch_id"],
                    row["is_snapshot"],
                    row["ability_names"],
                    _json({}),
                    row["messages_delta"],
                    row["messages_snapshot"],
                    row["action_results"],
                    row["metadata"],
                    row["timestamp"],
                )
                for row in rows
            ],
        )
        connection.commit()
    finally:
        connection.close()
