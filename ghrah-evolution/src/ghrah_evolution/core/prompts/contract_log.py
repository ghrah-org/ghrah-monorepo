# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""把会话轨迹渲染成 P0/label/P2/P3 共用的纯文本执行日志。

工具调用保留完整实参，工具结果只留占位符；``contracts`` 重新导出这些辅助
函数，保持原有 monkeypatch 接缝。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ghrah_evolution.core.domain.models import SessionTrajectory
from ghrah_evolution.core.prompts.session_view import compact_answer

__all__ = [
    "_APP_CONTEXT_MARKERS",
    "_fenced_text",
    "_render_agent_log",
    "_split_source_content",
    "_tool_arguments",
    "_tool_call_text",
]


_APP_CONTEXT_MARKERS = (
    "页面上下文（动作:",
    "应用事件：",
    "事件数据：",
    "界面状态（应用推送）：",
    "最近本地操作（应用推送）：",
)


def _split_source_content(content: str) -> tuple[str, str]:
    """按首个应用注入标记切开用户原文；注入部分保持源数据原样。"""
    positions = [
        position for marker in _APP_CONTEXT_MARKERS if (position := content.find(marker)) >= 0
    ]
    if not positions:
        return content.strip(), ""
    start = min(positions)
    return content[:start].strip(), content[start:].strip()


def _fenced_text(text: str) -> str:
    """用不会与正文冲突的 Markdown 围栏包住原文。"""
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}text\n{text}\n{fence}"


def _tool_arguments(arguments: Any) -> Any:
    """还原工具实参；部分来源会把参数存成 JSON 字符串。"""
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except TypeError, ValueError:
            return arguments
    return arguments


def _tool_call_text(call: Any) -> str:
    """把一次工具调用压成单行 Python 调用形式，保留完整实参。

    dict 参数写成 ``key=value``，list/tuple 按位置展开；值用 ``repr``，因此大文本
    会完整保留（以转义后的单行字符串呈现），不会再退化成只显示参数 key。
    """
    name = str(getattr(call, "name", "") or "tool")
    arguments = _tool_arguments(getattr(call, "arguments", ""))
    if isinstance(arguments, Mapping):
        rendered = ", ".join(f"{key}={value!r}" for key, value in arguments.items())
    elif isinstance(arguments, (list, tuple)):
        rendered = ", ".join(repr(value) for value in arguments)
    elif arguments in (None, ""):
        rendered = ""
    else:
        rendered = repr(arguments)
    return f"[tool_call] {name}({rendered})"


def _render_agent_log(trajectory: SessionTrajectory) -> str:
    """把轨迹整理成统一的论文式纯文本日志，供目标判定/打标等提示词共用。

    工具调用保留工具名与完整实参，工具结果只留占位符；这样不同阶段的模型输入
    结构一致，也能看到每次调用实际传了什么，同时避免把大段工具输出重复塞进 prompt。
    """
    sections: list[str] = []
    for line in trajectory.transcript:
        role = line.role.strip().lower()
        if role == "system":
            body = line.content.strip()
            if body:
                sections.append(f"## [turn {line.turn}] SYSTEM\n{_fenced_text(body)}")
            continue
        if role == "user":
            visible, app_context = _split_source_content(line.content)
            if visible:
                sections.append(f"## [turn {line.turn}] USER\n{visible}")
            if app_context:
                title = "APP CONTEXT" if visible else "EVENT"
                sections.append(f"## [turn {line.turn}] {title}\n{app_context}")
        elif role == "assistant":
            body = compact_answer(line.content).strip() if line.content.strip() else ""
            calls = [_tool_call_text(call) for call in line.tool_calls]
            if calls:
                body = "\n".join(part for part in (body, *calls) if part)
            if body:
                sections.append(f"## [turn {line.turn}] ASSISTANT\n{body}")
        elif role == "tool":
            name = line.tool_name or "tool"
            status = "" if line.success else " (failed)"
            sections.append(f"[tool result omitted: {name}{status}]")
    return "\n\n".join(sections)
