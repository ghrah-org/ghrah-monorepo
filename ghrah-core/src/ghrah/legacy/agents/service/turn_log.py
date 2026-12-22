"""轮次执行日志的主题输出，把生命周期、模型与工具事件清楚分区。"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from typing import Any

from ghrah.logging_format import LogTopic

_TURN = LogTopic("🔄", "轮次", "36;1")
_INPUT = LogTopic("🧠", "inputs", "35;1")
_STATE = LogTopic("📋", "执行状态", "33;1")
_TOOLS = LogTopic("🧰", "工具清单-装配侧清单 \n", "94;1")
_REQUEST = LogTopic("📡", "模型请求", "96;1")
_REPLY = LogTopic("💬", "模型回复", "92;1")
_TOOL_CALL = LogTopic("🛠", "工具调用", "93;1")
_TOOL_RESULT = LogTopic("📦", "工具结果", "32;1")
_VERBOSE_ENV = "GHRAH_TURN_LOG_VERBOSE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _verbose() -> bool:
    """是否显式开启完整对象日志，默认只打印便于排查的摘要。"""
    return os.environ.get(_VERBOSE_ENV, "").strip().lower() in _TRUTHY


def _short(value: object, limit: int = 8) -> str:
    """缩短标识符，保留可关联的前缀并附带省略号。"""
    text = str(value)
    return text if len(text) <= limit else f"{text[:limit]}…"


def _clip(value: object, limit: int = 160) -> str:
    """把任意值压成单行文本，超出长度时截断。"""
    text = " ".join(str(value).split())
    if not text:
        return "（空）"
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _fields(**fields: object) -> str:
    """渲染有序的 ``key=value`` 字段，布尔值使用小写。"""
    parts: list[str] = []
    for key, value in fields.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        else:
            rendered = str(value)
        parts.append(f"{key}={rendered}")
    return "  ".join(parts)


def _input_kind(item: object) -> str:
    """识别上下文条目类型，优先使用模型消息的 role。"""
    role = getattr(item, "role", None)
    if isinstance(role, str) and role:
        return role
    return {
        "ToolCall": "tool_call",
        "ToolResult": "tool_result",
        "Message": "message",
    }.get(type(item).__name__, type(item).__name__.lower())


def _input_preview(item: object) -> tuple[str, str]:
    """提取最近一条输入的简短角色与文本预览。"""
    role = _input_kind(item)
    text = getattr(item, "text", None)
    if isinstance(text, str):
        return role, _clip(text, 120)
    name = getattr(item, "name", None)
    if isinstance(name, str):
        return role, f"调用工具 {name}"
    if hasattr(item, "value"):
        return role, f"返回结果 {_clip(getattr(item, 'value'), 120)}"
    return role, _clip(repr(item), 120)


def _input_lines(inputs: Sequence[object]) -> list[str]:
    """把完整上下文列表压缩成组成统计、最新摘要和可选详细内容。"""
    counts: dict[str, int] = {}
    for item in inputs:
        kind = _input_kind(item)
        counts[kind] = counts.get(kind, 0) + 1
    composition = "  ".join(f"{kind}={count}" for kind, count in counts.items())
    if inputs:
        role, preview = _input_preview(inputs[-1])
        latest = f"最新  [{role}] {preview}"
    else:
        latest = "最新  （无）"
    lines = [f"组成  {composition or '（无）'}", latest]
    if _verbose():
        lines.append("完整上下文（详细模式）:")
        lines.extend(repr(item) for item in inputs)
    return lines


def _state_lines(state: Any) -> list[str]:
    """把执行检查点压缩成迭代、回复与端点信息，必要时展开原对象。"""
    history = getattr(state, "uncompressed_history", None)
    if isinstance(history, tuple) and len(history) == 2:
        history_text = f"{history[0]}..{history[1]}"
    else:
        history_text = str(history)
    reply = getattr(state, "reply", None)
    reply_text = "未生成" if reply is None else f"已生成 {len(str(reply))} 字"
    lines = [
        f"回复  {reply_text}",
        f"端点代次  {_short(getattr(state, 'endpoint_revision', '—'), 24)}",
        f"可见历史区间  {history_text}",
    ]
    if _verbose():
        lines.append(f"完整状态（详细模式）: {state!r}")
    return lines


def _tool_lines(tools: Sequence[object]) -> list[str]:
    """把工具声明列表渲染为一行一个工具的清单，详细信息显式开启。"""
    if not tools:
        return ["本轮没有可声明的工具"]
    lines: list[str] = []
    for index, tool in enumerate(tools, start=1):
        name = getattr(tool, "name", type(tool).__name__)
        ref = getattr(tool, "ref", None)
        identity = ""
        if ref is not None:
            package = getattr(ref, "package", "?")
            version = getattr(ref, "version", None)
            member = getattr(ref, "member", "?")
            coordinate = f"{package}@{version}" if version else str(package)
            identity = f"{coordinate}/{member}"
        spec = getattr(tool, "spec", None)
        description = getattr(spec, "description", "") if spec is not None else ""
        detail = f"  ·  {_clip(description, 90)}" if description else ""
        origin = f"  [{identity}]" if identity else ""
        lines.append(f"{index}. {name}{origin}{detail}")
    if _verbose():
        lines.extend(f"完整声明: {tool!r}" for tool in tools)
    return lines


class TurnLog:
    """轮次执行的主题日志门面，按固定主题发出单行事件或分区摘要。"""

    def __init__(self, logger: logging.Logger) -> None:
        """绑定目标 logger；格式化由 Core 的处理器按终端或文件选择。"""
        self._logger = logger

    def _emit(
        self,
        level: int,
        topic: LogTopic,
        title: str,
        lines: Sequence[str] = (),
    ) -> None:
        """写入带主题结构化字段的日志记录。"""
        plain = "\n".join((title, *lines)) if lines else title
        self._logger.log(
            level,
            plain,
            extra={
                "ghrah_topic": topic,
                "ghrah_title": title,
                "ghrah_lines": tuple(lines),
            },
        )

    def _event(
        self,
        level: int,
        topic: LogTopic,
        action: str,
        /,
        **fields: object,
    ) -> None:
        """写入一行带动作与字段的主题事件。"""
        detail = _fields(**fields)
        self._emit(level, topic, f"{action}  {detail}" if detail else action)

    def debug_idle(self, agent_id: object) -> None:
        """调试记录队列为空时的空闲状态。"""
        self._event(logging.DEBUG, _TURN, "空闲", agent=_short(agent_id))

    def turn_started(
        self,
        turn_id: object,
        agent_id: object,
        branch_id: object,
        delivery_id: object,
        *,
        resumed: bool,
    ) -> None:
        """记录轮次开始及其领取、分支与恢复信息。"""
        self._event(
            logging.INFO,
            _TURN,
            "开始",
            turn=_short(turn_id),
            agent=_short(agent_id),
            branch=_short(branch_id),
            delivery=_short(delivery_id),
            resumed=resumed,
        )

    def turn_paused(self, turn_id: object, iterations: int) -> None:
        """记录轮次按暂停意图保存检查点。"""
        self._event(logging.INFO, _TURN, "暂停", turn=_short(turn_id), iter=iterations)

    def turn_completed(self, turn_id: object, iterations: int) -> None:
        """记录轮次正常完成。"""
        self._event(logging.INFO, _TURN, "完成", turn=_short(turn_id), iter=iterations)

    def turn_settled(self, turn_id: object, state: object) -> None:
        """记录工具直接结算整轮的终态。"""
        self._event(logging.INFO, _TURN, "由工具结算", turn=_short(turn_id), state=state)

    def turn_hard_paused(self, turn_id: object, iterations: int) -> None:
        """记录轮次因硬暂停而取消在途调用。"""
        self._event(logging.INFO, _TURN, "硬暂停", turn=_short(turn_id), iter=iterations)

    def turn_cancelled(self, turn_id: object) -> None:
        """记录宿主取消正在执行的轮次。"""
        self._event(logging.WARNING, _TURN, "已取消", turn=_short(turn_id))

    def turn_stale(self, turn_id: object, code: object) -> None:
        """记录旧轮次领取已换代、交由上层重新领取。"""
        self._event(logging.WARNING, _TURN, "领取已换代", turn=_short(turn_id), code=code)

    def turn_exception_paused(self, turn_id: object, code: object) -> None:
        """记录错误被保存为可恢复的轮次暂停。"""
        self._event(logging.WARNING, _TURN, "异常暂停", turn=_short(turn_id), code=code)

    def turn_failed(self, turn_id: object, code: object, error: object) -> None:
        """记录轮次进入失败终态，错误摘要单独成行以免挤占主题标题。"""
        detail = _fields(turn=_short(turn_id), code=code)
        self._emit(logging.ERROR, _TURN, f"失败  {detail}", [f"错误  {_clip(error, 300)}"])

    def turn_budget_exhausted(self, turn_id: object, iterations: int) -> None:
        """记录轮次迭代预算耗尽。"""
        self._event(
            logging.WARNING,
            _TURN,
            "预算耗尽",
            turn=_short(turn_id),
            iter=iterations,
        )

    def context(self, turn_id: object, inputs: Sequence[object]) -> None:
        """记录模型输入的组成与最新消息摘要。"""
        detail = _fields(turn=_short(turn_id), messages=len(inputs))
        self._emit(logging.INFO, _INPUT, detail, _input_lines(inputs))

    def state(self, turn_id: object, state: Any) -> None:
        """记录执行检查点的迭代、回复与端点摘要。"""
        iterations = getattr(state, "iterations", "?")
        inputs = getattr(state, "inputs", ())
        detail = _fields(turn=_short(turn_id), iteration=iterations, inputs=len(inputs))
        self._emit(logging.INFO, _STATE, detail, _state_lines(state))

    def tools(self, turn_id: object, tools: Sequence[object]) -> None:
        """记录当前模型步骤可用的工具声明清单。"""
        detail = _fields(turn=_short(turn_id), count=len(tools))
        self._emit(logging.INFO, _TOOLS, detail, _tool_lines(tools))

    def model_requested(
        self,
        turn_id: object,
        call_id: object,
        *,
        tool_count: int,
        message_count: int,
    ) -> None:
        """记录发往模型的请求及其携带的工具、消息数量。"""
        self._event(
            logging.INFO,
            _REQUEST,
            "发送",
            turn=_short(turn_id),
            call=_short(call_id),
            messages=message_count,
            tools=tool_count,
        )

    def model_request_failed(self, turn_id: object, call_id: object, code: object) -> None:
        """记录模型请求返回错误。"""
        self._event(
            logging.WARNING,
            _REQUEST,
            "请求失败",
            turn=_short(turn_id),
            call=_short(call_id),
            code=code,
        )

    def model_receipt_error(self, turn_id: object, call_id: object, code: object) -> None:
        """记录模型回执内的错误。"""
        self._event(
            logging.WARNING,
            _REPLY,
            "回执错误",
            turn=_short(turn_id),
            call=_short(call_id),
            code=code,
        )

    def tool_batch_planned(self, turn_id: object, call_id: object, names: Sequence[str]) -> None:
        """记录模型回执中计划执行的受管工具批次。"""
        self._event(
            logging.INFO,
            _TOOL_CALL,
            "计划批次",
            turn=_short(turn_id),
            call=_short(call_id),
            tools=", ".join(names) or "（无）",
        )

    def tool_batch_completed(self, turn_id: object, call_id: object) -> None:
        """记录模型回执的受管工具批次全部执行完毕。"""
        self._event(
            logging.INFO,
            _TOOL_RESULT,
            "批次完成",
            turn=_short(turn_id),
            call=_short(call_id),
        )

    def model_replied(self, turn_id: object, call_id: object, chars: int) -> None:
        """记录模型返回最终文本及字符数。"""
        self._event(
            logging.INFO,
            _REPLY,
            "最终回复",
            turn=_short(turn_id),
            call=_short(call_id),
            chars=chars,
        )

    def tool_called(self, call_id: object, tool: object) -> None:
        """记录旧通道开始执行一个模型请求的工具。"""
        self._event(logging.INFO, _TOOL_CALL, "调用", call=_short(call_id), tool=tool)

    def tool_ended_turn(self, call_id: object, tool: object) -> None:
        """记录工具直接结束整轮并产生最终回复。"""
        self._event(
            logging.INFO,
            _TOOL_RESULT,
            "结束轮次",
            call=_short(call_id),
            tool=tool,
        )

    def tool_returned(self, call_id: object, tool: object) -> None:
        """记录工具返回结果并继续下一轮模型推理。"""
        self._event(logging.INFO, _TOOL_RESULT, "返回", call=_short(call_id), tool=tool)
