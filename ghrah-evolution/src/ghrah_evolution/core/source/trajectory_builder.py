# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹重建的消息累计器：解析消息块与工具结果，按顺序累计 transcript 与 segments。

只做内容解析与逐消息归集；节点选择、能力归并和包写出由调用方负责。
"""

from __future__ import annotations

import ast
import json
from typing import Any

from ghrah_evolution.core.domain.models import Segment, ToolCall, TranscriptLine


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
