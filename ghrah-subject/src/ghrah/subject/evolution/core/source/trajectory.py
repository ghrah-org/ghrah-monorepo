# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹重建：把一个 session 分支重建为一条会话轨迹。

只做重建与事实归集，不派生 outcome、不调用模型、不做目标识别。消息顺序、
turn 编号与工具结果配对在此一次产生，后续阶段只读。

会话库的真实形状：
- ``nodes`` 一行是一次 LLM 迭代，``iteration`` 是链深度，不是 turn；
- 根节点 ``messages_snapshot`` 只有 system 消息；
- ``messages_delta`` 的元素是 ``{role, content_blocks[], metadata}``；
- ``tool_result.content`` 是 Python repr，不是 JSON；
- ``action_results`` 与同一节点的工具调用按顺序对应，没有 tool_call_id。
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import PackageWriteError, TrajectoryError
from ghrah.subject.evolution.core.domain.ids import trajectory_id
from ghrah.subject.evolution.core.domain.models import (
    AbilityUse,
    MemberUse,
    Segment,
    SessionRef,
    SessionTrajectory,
    ToolCall,
    TranscriptLine,
)
from ghrah.subject.evolution.core.source.sqlite import SqliteSessionSource

__all__ = ["normalize_session", "write_trajectory_package"]

_FRAMEWORK_TOOLS = frozenset({"init", "conversation"})
_MAX_SUMMARY = 120


def _json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return default


def _json_list(value: Any) -> list[Any]:
    loaded = _json_value(value, [])
    return loaded if isinstance(loaded, list) else []


def _json_object(value: Any) -> dict[str, Any]:
    loaded = _json_value(value, {})
    return loaded if isinstance(loaded, dict) else {}


def _text_blocks(blocks: list[Any]) -> str:
    texts: list[str] = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str) and text:
                texts.append(text)
    return "\n".join(texts)


def _reasoning_blocks(blocks: list[Any]) -> str:
    texts: list[str] = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "reasoning":
            text = block.get("reasoning")
            if isinstance(text, str) and text:
                texts.append(text)
    return "\n".join(texts)


def _parse_tool_content(value: Any) -> Any:
    """外层 Python repr 解析；失败时保留原文。"""
    if not isinstance(value, str):
        return value
    try:
        return ast.literal_eval(value)
    except ValueError, SyntaxError:
        return value


def _action_data(action_results: list[Any], index: int) -> Any:
    if index >= len(action_results):
        return None
    entry = action_results[index]
    if not isinstance(entry, dict):
        return None
    result = entry.get("action_result")
    if not isinstance(result, dict):
        return None
    return result.get("data")


def _message_meta(message: dict[str, Any]) -> dict[str, Any]:
    meta = message.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _meta_string(meta: dict[str, Any], key: str) -> str | None:
    value = meta.get(key)
    return value if isinstance(value, str) else None


class _Builder:
    """按消息顺序累计 transcript 与 segments。"""

    def __init__(self) -> None:
        self.lines: list[TranscriptLine] = []
        self.segments: list[dict[str, Any]] = []
        self.turn = 0
        self.current_segment: dict[str, Any] | None = None
        self.call_names: dict[str, str] = {}
        self.called: dict[str, int] = {}
        self.failed: dict[str, int] = {}
        self.model: str | None = None
        self.tool_error_count = 0
        self.action_index = 0
        # alias → skill key → 首次加载 turn；load_skill 结果里带 member=skill/<key>。
        self.loaded_skills: dict[str, dict[str, int]] = {}

    def see_node_metadata(self, metadata: dict[str, Any]) -> None:
        if self.model is not None:
            return
        response = metadata.get("response_metadata")
        if isinstance(response, dict) and isinstance(response.get("model"), str):
            self.model = response["model"]
        elif isinstance(metadata.get("model"), str):
            self.model = metadata["model"]

    def begin_node(self) -> None:
        """一个 nodes 行内部的 action_results 计数从 0 开始。"""
        self.action_index = 0

    def _touch_segment(self) -> None:
        if self.current_segment is None:
            return
        self.current_segment["end_turn"] = max(
            int(self.current_segment["end_turn"]),
            self.turn,
        )

    def append_system(self, content: str) -> None:
        self.lines.append(TranscriptLine(turn=1, role="system", content=content))

    def append_user(self, message: dict[str, Any]) -> None:
        if self.current_segment is not None:
            self.current_segment["end_turn"] = max(
                int(self.current_segment["end_turn"]),
                self.turn,
            )
        self.turn += 1
        meta = _message_meta(message)
        index = len(self.segments) + 1
        segment: dict[str, Any] = {
            "index": index,
            "start_turn": self.turn,
            "end_turn": self.turn,
            "message_id": _meta_string(meta, "message_id"),
            "delivery_id": _meta_string(meta, "delivery_id"),
            "kind": "task" if index == 1 else "unknown",
            "feedback": None
            if index == 1
            else {"relation": "unknown", "confidence": "low", "evidence_turns": []},
        }
        self.segments.append(segment)
        self.current_segment = segment
        blocks = _blocks(message)
        self.lines.append(
            TranscriptLine(
                turn=self.turn,
                role="user",
                content=_text_blocks(blocks) or _plain_content(message),
            )
        )

    def append_ai(self, message: dict[str, Any]) -> None:
        if self.turn == 0:
            self.turn = 1
        blocks = _blocks(message)
        calls: list[ToolCall] = []
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_call":
                continue
            call_id = str(block.get("id") or "")
            name = str(block.get("name") or "")
            arguments = block.get("arguments")
            call = ToolCall(
                id=call_id,
                name=name,
                arguments=arguments if isinstance(arguments, dict) else {},
            )
            calls.append(call)
            if call_id and name:
                self.call_names[call_id] = name
            self.called[name] = self.called.get(name, 0) + 1
        meta = _message_meta(message)
        if self.model is None:
            if isinstance(meta.get("model"), str):
                self.model = meta["model"]
            response = meta.get("response_metadata")
            if (
                self.model is None
                and isinstance(response, dict)
                and isinstance(response.get("model"), str)
            ):
                self.model = response["model"]
        self.lines.append(
            TranscriptLine(
                turn=self.turn,
                role="assistant",
                content=_text_blocks(blocks) or _plain_content(message),
                reasoning=_reasoning_blocks(blocks),
                tool_calls=tuple(calls),
            )
        )
        self._touch_segment()

    def _record_loaded_skill(self, tool_name: str, data: Any) -> None:
        """记录 load_skill 结果里的 skill 成员；不是所有工具结果都带该字段。"""
        if tool_name != "load_skill" or not isinstance(data, dict):
            return
        member = data.get("member")
        if not isinstance(member, str) or not member.startswith("skill/"):
            return
        key = member.split("/", 1)[1]
        if not key:
            return
        alias = data.get("alias")
        if not isinstance(alias, str) or not alias:
            full_name = data.get("full_name")
            alias = full_name.split("/", 1)[0] if isinstance(full_name, str) else ""
        if not alias:
            return
        self.loaded_skills.setdefault(alias, {}).setdefault(key, self.turn)

    def append_tool(
        self,
        message: dict[str, Any],
        action_results: list[Any],
    ) -> None:
        if self.turn == 0:
            self.turn = 1
        for block in _blocks(message):
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            call_id = str(block.get("tool_call_id") or "")
            tool_name = self.call_names.get(call_id, "")
            if not tool_name:
                value = block.get("name")
                tool_name = value if isinstance(value, str) else ""
            content = block.get("content")
            success = bool(block.get("success", True))
            if not success:
                self.tool_error_count += 1
                if tool_name:
                    self.failed[tool_name] = self.failed.get(tool_name, 0) + 1
            data = _action_data(action_results, self.action_index)
            if data is None:
                data = _parse_tool_content(content)
            self._record_loaded_skill(tool_name, data)
            self.lines.append(
                TranscriptLine(
                    turn=self.turn,
                    role="tool",
                    content=content if isinstance(content, str) else str(content),
                    tool_name=tool_name,
                    tool_call_id=call_id,
                    success=success,
                    data=data,
                )
            )
            self.action_index += 1
        self._touch_segment()

    def finish(self) -> None:
        if self.current_segment is not None:
            self.current_segment["end_turn"] = max(
                int(self.current_segment["end_turn"]),
                self.turn,
            )

    def segments_value(self) -> tuple[Segment, ...]:
        return tuple(
            Segment(
                index=int(item["index"]),
                start_turn=int(item["start_turn"]),
                end_turn=int(item["end_turn"]),
                message_id=item["message_id"],
                delivery_id=item["delivery_id"],
                kind=str(item["kind"]),
                feedback=item["feedback"],
            )
            for item in self.segments
        )

    def turn_count(self) -> int:
        from_lines = max((line.turn for line in self.lines), default=1)
        from_segments = max((int(item["end_turn"]) for item in self.segments), default=1)
        return max(1, from_lines, from_segments)


def _blocks(message: dict[str, Any]) -> list[Any]:
    blocks = message.get("content_blocks")
    return blocks if isinstance(blocks, list) else []


def _plain_content(message: dict[str, Any]) -> str:
    content = message.get("content")
    return content if isinstance(content, str) else ""


def _root_snapshot(nodes: tuple[Any, ...]) -> Any | None:
    for node in nodes:
        if bool(node["is_snapshot"]) and node["parent_id"] is None:
            return node
    for node in nodes:
        if bool(node["is_snapshot"]):
            return node
    return None


def _node_timestamp(node: Any) -> str | None:
    value = node["timestamp"]
    return str(value) if value is not None else None


def _terminated_by(deliveries: tuple[dict[str, Any], ...]) -> str:
    requests = [row for row in deliveries if row.get("consumed_node_id") is not None]
    if not requests:
        return "unknown"
    states = {str(row.get("state") or "") for row in requests}
    if any(state in {"failed", "interrupted"} for state in states):
        return "error"
    if any(row.get("error") for row in requests):
        return "error"
    if states == {"completed"}:
        return "user_end"
    return "unknown"


def _abilities(
    builder: _Builder,
    bindings: dict[str, Any],
    ability_catalog: dict[str, dict[str, Any]],
) -> tuple[AbilityUse, ...]:
    groups: dict[str, dict[str, Any]] = {}
    for name in sorted(builder.called):
        if name in _FRAMEWORK_TOOLS:
            continue
        binding = bindings.get(name)
        if binding is None:
            full_name = "unattributed"
            member_key = name
            member_type = "unknown"
            version = None
            digest = None
        else:
            full_name = binding.full_name or binding.alias or "unattributed"
            member_key = binding.member
            member_type = binding.member_type
            version = binding.version
            digest = binding.version_digest
        group = groups.setdefault(
            full_name,
            {"version": version, "digest": digest, "members": {}},
        )
        if group["version"] is None:
            group["version"] = version
        if group["digest"] is None:
            group["digest"] = digest
        group["members"][member_key] = MemberUse(
            key=member_key,
            type=member_type,
            called=builder.called.get(name, 0),
            failed=builder.failed.get(name, 0),
        )
    for alias, loaded in builder.loaded_skills.items():
        identity = ability_catalog.get(alias, {})
        full_name = str(identity.get("full_name") or "unattributed")
        group = groups.setdefault(
            full_name,
            {
                "version": identity.get("version"),
                "digest": identity.get("version_digest"),
                "members": {},
            },
        )
        if group["version"] is None:
            group["version"] = identity.get("version")
        if group["digest"] is None:
            group["digest"] = identity.get("version_digest")
        for key, turn in loaded.items():
            existing = group["members"].get(key)
            if existing is None:
                group["members"][key] = MemberUse(
                    key=key,
                    type="skill",
                    loaded_turns=(turn,),
                )
            else:
                group["members"][key] = MemberUse(
                    key=key,
                    type="skill",
                    loaded_turns=tuple(sorted({*existing.loaded_turns, turn})),
                    references_read=existing.references_read,
                    called=existing.called,
                    failed=existing.failed,
                )
    return tuple(
        AbilityUse(
            full_name=full_name,
            version=group["version"],
            version_digest=group["digest"],
            members=tuple(group["members"][key] for key in sorted(group["members"])),
        )
        for full_name, group in sorted(groups.items())
    )


def _task_summary(builder: _Builder, session: SessionRef) -> str:
    for line in builder.lines:
        if line.role == "user" and line.content.strip():
            text = " ".join(line.content.split())
            return text[:_MAX_SUMMARY]
    name = session.name.strip() if session.name else ""
    return name[:_MAX_SUMMARY] or session.session_id


def normalize_session(
    source: SqliteSessionSource,
    session_id: str,
    *,
    branch_id: str | None = None,
) -> SessionTrajectory:
    """把一个 session 分支重建为一条会话轨迹。

    Args:
        source: 已打开、只读的会话源。
        session_id: 会话标识。
        branch_id: 可选分支；缺省取 active_branch_id，再缺省取第一个。

    Returns:
        ``SessionTrajectory``；``transcript`` 与 ``segments`` 已按整条会话编号。

    Raises:
        SessionNotFound: 会话不存在。
        BranchNotFound: 指定分支不存在。
        TrajectoryError: 节点为空，或消息结构无法解析。
    """
    session = source.get_session(session_id)
    branch = source.choose_branch(session, branch_id)
    nodes = source.nodes(session_id, branch.branch_id)
    if not nodes:
        raise TrajectoryError(f"会话 {session_id} 分支 {branch.branch_id} 没有节点")

    builder = _Builder()
    root = _root_snapshot(nodes)
    has_system = False
    if root is not None:
        for message in _json_list(root["messages_snapshot"]):
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "system":
                builder.append_system(_text_blocks(_blocks(message)) or _plain_content(message))
                has_system = True
            elif role == "user":
                builder.append_user(message)
            elif role == "ai":
                builder.append_ai(message)
            elif role == "tool":
                builder.append_tool(message, [])
    if not has_system and session.system_prompt:
        builder.append_system(session.system_prompt)
        has_system = True

    for node in nodes:
        if root is not None and node["id"] == root["id"]:
            continue
        builder.see_node_metadata(_json_object(node["metadata"]))
        builder.begin_node()
        action_results = _json_list(node["action_results"])
        for message in _json_list(node["messages_delta"]):
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "system":
                builder.append_system(_text_blocks(_blocks(message)) or _plain_content(message))
            elif role == "user":
                builder.append_user(message)
            elif role == "ai":
                builder.append_ai(message)
            elif role == "tool":
                builder.append_tool(message, action_results)
    builder.finish()

    started_at = _node_timestamp(nodes[0]) or session.created_at
    ended_at = _node_timestamp(nodes[-1])
    bindings = source.tool_bindings()
    abilities = _abilities(builder, bindings, source.ability_catalog())
    return SessionTrajectory(
        traj_id=trajectory_id(session.session_id, branch.branch_id, started_at),
        session_id=session.session_id,
        branch_id=branch.branch_id,
        started_at=started_at,
        ended_at=ended_at,
        turn_count=builder.turn_count(),
        model=builder.model,
        terminated_by=_terminated_by(source.deliveries(session_id)),
        task_summary=_task_summary(builder, session),
        transcript=tuple(builder.lines),
        segments=builder.segments_value(),
        abilities=abilities,
        surface_source="registry_current" if bindings else "heuristic",
        surface_confidence="medium" if any(item.version_digest for item in abilities) else "low",
        signals={
            "downstream_ok": None,
            "explicit_positive": False,
            "explicit_negative": False,
            "rework_count": 0,
            "tool_error_count": builder.tool_error_count,
            "adopted_hint": None,
        },
        replayable=False,
        multi_task=False,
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


def write_trajectory_package(
    trajectory: SessionTrajectory,
    output_root: str | Path,
) -> Path:
    """把一条会话轨迹写到 ``output_root/<traj_id>/``。

    Args:
        trajectory: 轨迹重建产出的轨迹。
        output_root: 轨迹根目录，不存在时创建。

    Returns:
        目标目录。

    Raises:
        PackageWriteError: 目标已存在、写入失败或内容无法序列化。
    """
    root = Path(output_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / trajectory.traj_id
    if target.exists():
        raise PackageWriteError(f"轨迹目录已存在: {target}")

    temp = Path(tempfile.mkdtemp(prefix=f".{trajectory.traj_id}.", dir=root))
    try:
        _write_json(temp / "meta.json", _meta(trajectory))
        _write_jsonl(temp / "transcript.jsonl", [_line(line) for line in trajectory.transcript])
        (temp / "artifacts").mkdir()
        (temp / "input_snapshot").mkdir()
        os.replace(temp, target)
    except (OSError, TypeError, ValueError) as exc:
        shutil.rmtree(temp, ignore_errors=True)
        raise PackageWriteError(f"写出轨迹包失败: {target}") from exc
    return target
