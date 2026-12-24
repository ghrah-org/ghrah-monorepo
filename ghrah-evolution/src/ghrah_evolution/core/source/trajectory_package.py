# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹包序列化：把轨迹事实映射为 meta 与 transcript 的 JSON 结构并写出文本文件。

只负责结构与编码，不决定文件布局、临时目录或原子替换。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ghrah_evolution.core.domain.models import (
    AbilityUse,
    Segment,
    SessionTrajectory,
    ToolCall,
    TranscriptLine,
)


def _json_safe(value: Any) -> Any:
    """把工具结果收敛到 JSON 可表示的类型；不可表示时用 ``str`` 保留。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    return str(value)


def _tool_call(call: ToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "name": call.name,
        "arguments": _json_safe(call.arguments),
    }


def _line(line: TranscriptLine) -> dict[str, Any]:
    return {
        "turn": line.turn,
        "role": line.role,
        "content": line.content,
        "reasoning": line.reasoning,
        "tool_calls": [_tool_call(call) for call in line.tool_calls],
        "tool_name": line.tool_name,
        "tool_call_id": line.tool_call_id,
        "success": line.success,
        "data": _json_safe(line.data),
    }


def _segment(segment: Segment) -> dict[str, Any]:
    return {
        "index": segment.index,
        "start_turn": segment.start_turn,
        "end_turn": segment.end_turn,
        "message_id": segment.message_id,
        "delivery_id": segment.delivery_id,
        "kind": segment.kind,
        "feedback": _json_safe(segment.feedback),
    }


def _ability(ability: AbilityUse) -> dict[str, Any]:
    return {
        "full_name": ability.full_name,
        "version": ability.version,
        "version_digest": ability.version_digest,
        "members": [
            {
                "key": member.key,
                "type": member.type,
                "loaded_turns": list(member.loaded_turns),
                "references_read": list(member.references_read),
                "called": member.called,
                "failed": member.failed,
            }
            for member in ability.members
        ],
    }


def _meta(trajectory: SessionTrajectory) -> dict[str, Any]:
    return {
        "traj_id": trajectory.traj_id,
        "session_id": trajectory.session_id,
        "branch_id": trajectory.branch_id,
        "continued_from": None,
        "boundary_source": "upstream",
        "segments": [_segment(segment) for segment in trajectory.segments],
        "multi_task": trajectory.multi_task,
        "started_at": trajectory.started_at,
        "ended_at": trajectory.ended_at,
        "turn_count": trajectory.turn_count,
        "agent_version": None,
        "model": trajectory.model,
        "harness_version": None,
        "task_summary": trajectory.task_summary,
        "terminated_by": trajectory.terminated_by,
        "abilities": [_ability(ability) for ability in trajectory.abilities],
        "surface": {
            "captured_turn": 1,
            "source": trajectory.surface_source,
            "confidence": trajectory.surface_confidence,
            "members": [],
        },
        "signals": _json_safe(trajectory.signals),
        "acceptance": None,
        "replayable": trajectory.replayable,
    }


def _write_json(path: Path, value: Any) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_jsonl(path: Path, lines: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for line in lines:
            handle.write(json.dumps(line, ensure_ascii=False, sort_keys=False) + "\n")
