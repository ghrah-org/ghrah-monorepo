"""轮次执行日志的主题输出，把生命周期、模型与工具事件清楚分区。"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from functools import wraps
from typing import Any

from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.logging_format import LogTopic

_TURN = LogTopic("🔄", "轮次", "36;1")
_INPUT = LogTopic("🧠", "inputs", "35;1")
_STATE = LogTopic("📋", "执行状态", "33;1")
_TOOLS = LogTopic("🧰", "工具清单", "94;1")
_REQUEST = LogTopic("📡", "模型请求", "96;1")
_REPLY = LogTopic("💬", "模型回复", "92;1")
_TOOL_CALL = LogTopic("🛠", "工具调用", "93;1")
_TOOL_RESULT = LogTopic("📦", "工具结果", "32;1")
_VERBOSE_ENV = "GHRAH_TURN_LOG_VERBOSE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _verbose() -> bool:
    """是否显式开启经过筛选的消息预览。"""
    return os.environ.get(_VERBOSE_ENV, "").strip().lower() in _TRUTHY


def _best_effort[**P](write: Callable[P, None]) -> Callable[P, None]:
    """日志处理器或投影异常不应改变轮次结果，也不能递归尝试写日志。"""

    @wraps(write)
    def guarded(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            write(*args, **kwargs)
        except Exception:
            pass

    return guarded


_SENSITIVE = re.compile(
    r"authorization|bearer\s|basic\s|cookie|password|passwd|secret|token|api[-_ ]?key|"
    r"private[ _-]?key|credential|密码|密钥|令牌|sk[-_]|gh[pousr]_|github_pat_|AKIA|ASIA|"
    r"://|eyJ[\w-]+\.|[A-Za-z0-9+/=_-]{32,}",
    re.I,
)


def _short(value: object, limit: int = 8) -> str:
    """只接受单行标识。内部随机身份使用短前缀。"""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value):
        return "—"
    if not re.fullmatch("[0-9a-f]{32}", value) and _SENSITIVE.search(value):
        return "…"
    return value if len(value) <= limit else f"{value[:limit]}…"


def _code(value: object) -> str:
    """外部错误内容不能当作错误码写入。"""
    return (
        value
        if isinstance(value, str) and re.fullmatch("[A-Z][A-Z0-9_]{0,79}", value)
        else "UNKNOWN"
    )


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
    if role in ("system", "user", "assistant"):
        return role
    return {
        "ToolCall": "tool_call",
        "ToolResult": "tool_result",
        "Message": "message",
    }.get(type(item).__name__, "other")


def _input_lines(inputs: Sequence[object]) -> list[str]:
    """仅在详细模式下投影消息正文，工具参数、结果及附件不参与渲染。"""
    counts: dict[str, int] = {}
    for item in inputs:
        kind = _input_kind(item)
        counts[kind] = counts.get(kind, 0) + 1
    composition = "  ".join(f"{kind}={count}" for kind, count in counts.items())
    lines = [f"组成  {composition or '（无）'}"]
    if _verbose():
        for item in inputs:
            text = getattr(item, "text", None)
            if isinstance(text, str):
                preview = "（已隐藏）"
                if len(text) <= 512 and not _SENSITIVE.search(text) and text.isprintable():
                    preview = text
                lines.append(f"[{_input_kind(item)}] {preview}")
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

    @_best_effort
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
        self._event(logging.WARNING, _TURN, "领取已换代", turn=_short(turn_id), code=_code(code))

    def turn_exception_paused(self, turn_id: object, code: object) -> None:
        """记录错误被保存为可恢复的轮次暂停。"""
        self._event(logging.WARNING, _TURN, "异常暂停", turn=_short(turn_id), code=_code(code))

    def turn_failed(self, turn_id: object, code: object) -> None:
        """只记录错误码，异常栈和模型诊断仍由原失败回执保管。"""
        self._event(logging.ERROR, _TURN, "失败", turn=_short(turn_id), code=_code(code))

    def turn_budget_exhausted(self, turn_id: object, iterations: int) -> None:
        """记录轮次迭代预算耗尽。"""
        self._event(
            logging.WARNING,
            _TURN,
            "预算耗尽",
            turn=_short(turn_id),
            iter=iterations,
        )

    @_best_effort
    def context(self, turn_id: object, inputs: Sequence[object]) -> None:
        """记录实际发往模型的输入组成。"""
        if self._logger.isEnabledFor(logging.INFO):
            detail = _fields(turn=_short(turn_id), messages=len(inputs))
            self._emit(logging.INFO, _INPUT, f"上下文  {detail}", _input_lines(inputs))

    @_best_effort
    def state(self, turn_id: object, state: Any) -> None:
        """只投影检查点的位置与计数，绝不展开检查点对象。"""
        self._event(
            logging.INFO,
            _STATE,
            "检查点",
            turn=_short(turn_id),
            iteration=state.iterations,
            inputs=len(state.inputs),
            has_reply=state.reply is not None,
        )

    @_best_effort
    def tools(self, turn_id: object, tools: Sequence[object]) -> None:
        """只记录实际声明的工具数量，不转储描述、参数或默认值。"""
        self._event(logging.INFO, _TOOLS, "声明", turn=_short(turn_id), count=len(tools))

    def model_restored(self, turn_id: object, call_id: object) -> None:
        """恢复已收存的回执，无须再次请求模型。"""
        self._event(logging.INFO, _REPLY, "恢复回执", turn=_short(turn_id), call=_short(call_id))

    def model_interrupted(self, turn_id: object, call_id: object) -> None:
        """本次物理尝试在等待结果时被中断。"""
        self._event(logging.INFO, _REQUEST, "中断", turn=_short(turn_id), call=_short(call_id))

    def model_requested(
        self,
        turn_id: object,
        call_id: object,
        *,
        tool_count: int,
        message_count: int,
        retry: bool = False,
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
            retry=retry,
        )

    def model_request_failed(self, turn_id: object, call_id: object, code: object) -> None:
        """记录模型请求返回错误。"""
        self._event(
            logging.WARNING,
            _REQUEST,
            "请求失败",
            turn=_short(turn_id),
            call=_short(call_id),
            code=_code(code),
        )

    def model_receipt_error(self, turn_id: object, call_id: object, code: object) -> None:
        """记录模型回执内的错误。"""
        self._event(
            logging.WARNING,
            _REPLY,
            "回执错误",
            turn=_short(turn_id),
            call=_short(call_id),
            code=_code(code),
        )

    def tool_batch_planned(
        self, turn_id: object, call_id: object, *, iteration: int, count: int
    ) -> None:
        """按采用的模型决定登记工具批次，恢复后仍能按迭代号关联。"""
        self._event(
            logging.INFO,
            _TOOL_CALL,
            "计划批次",
            turn=_short(turn_id),
            call=_short(call_id),
            iteration=iteration,
            count=count,
        )

    def tool_batch_completed(self, turn_id: object, iteration: int) -> None:
        """该次决定的全部工具结果已进入下一步输入。"""
        self._event(
            logging.INFO, _TOOL_RESULT, "批次完成", turn=_short(turn_id), iteration=iteration
        )

    @_best_effort
    def model_received(
        self, turn_id: str, call_id: str, answer: str | ToolCall | MeteredReply
    ) -> None:
        """投影已保存的回执。采用工具决定与恢复回执由各自的执行点记录。"""
        if isinstance(answer, MeteredReply) and answer.error is not None:
            self.model_receipt_error(turn_id, call_id, answer.error)
        elif isinstance(answer, str):
            self.model_replied(turn_id, call_id, len(answer))
        elif isinstance(answer, ToolCall) or answer.tool_calls:
            count = 1 if isinstance(answer, ToolCall) else len(answer.tool_calls)
            self._event(
                logging.INFO,
                _REPLY,
                "工具回复",
                turn=_short(turn_id),
                call=_short(call_id),
                count=count,
            )
        elif isinstance(answer.text, str):
            self.model_replied(turn_id, call_id, len(answer.text))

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

    def tool_called(self, call_id: object, tool: object, *, turn_id: object) -> None:
        """记录通过授权后发出的工具调用。"""
        self._event(
            logging.INFO,
            _TOOL_CALL,
            "调用",
            turn=_short(turn_id),
            call=_short(call_id),
            tool=_short(tool, 48),
        )

    def tool_ended_turn(self, call_id: object, tool: object, *, turn_id: object) -> None:
        """工具回执直接结束轮次。"""
        self._event(
            logging.INFO,
            _TOOL_RESULT,
            "结束轮次",
            turn=_short(turn_id),
            call=_short(call_id),
            tool=_short(tool, 48),
        )

    def tool_returned(
        self, call_id: object, tool: object, *, turn_id: object, error: str | None = None
    ) -> None:
        """只记录已提交的回执身份和错误码，不展开工具结果。"""
        self._event(
            logging.WARNING if error else logging.INFO,
            _TOOL_RESULT,
            "返回",
            turn=_short(turn_id),
            call=_short(call_id),
            tool=_short(tool, 48),
            **({"code": _code(error)} if error else {}),
        )


# 拆分后的执行步骤沿用同一日志来源，终端和文件由宿主统一装配。
turn_log = TurnLog(logging.getLogger(f"{__package__}.turn_service"))
