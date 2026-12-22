"""轮次主题日志的渲染、摘要与详细模式测试。"""

from __future__ import annotations

import io
import logging
from types import SimpleNamespace

import pytest
from ghrah.legacy.ability.records import BoundTool, ToolRef, ToolSpec
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.turn_log import TurnLog
from ghrah.legacy.chat.actor import Message
from ghrah.logging_format import CoreLogFormatter

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_TURN_ID = "4f2a1b9c8e7d6c5b4a39281706f5e4d3"
_CALL_ID = "abcdef0123456789abcdef0123456789"


def _capture(*, color: bool = False) -> tuple[logging.Logger, io.StringIO]:
    """构造独立 logger，把日志渲染到内存流。"""
    stream = io.StringIO()
    logger = logging.Logger("test.turn")
    logger.setLevel(logging.DEBUG)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(CoreLogFormatter(color=color, fmt=_FORMAT))
    logger.addHandler(handler)
    return logger, stream


def test_context_defaults_to_composition_and_latest_preview() -> None:
    """上下文默认只显示组成与最新条目，不倾倒系统提示词和工具载荷。"""
    logger, stream = _capture()
    inputs = [
        Message("system", "你是助手 " * 40),
        Message("user", "帮我检查模板"),
        ToolCall("call-1", "read_file", {"path": "template.py"}, ""),
        ToolResult("call-1", "ok"),
    ]

    TurnLog(logger).context(_TURN_ID, inputs)

    rendered = stream.getvalue()
    assert "🧠 inputs │ turn=4f2a1b9c…  messages=4" in rendered
    assert "│ 组成  system=1  user=1  tool_call=1  tool_result=1" in rendered
    assert "│ 最新  [tool_result] 返回结果 ok" in rendered
    assert "你是助手" not in rendered
    assert "template.py" not in rendered
    assert "\x1b[" not in rendered


def test_context_verbose_mode_includes_full_objects(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式开启详细模式后保留完整对象，便于深入排查模型输入。"""
    monkeypatch.setenv("GHRAH_TURN_LOG_VERBOSE", "1")
    logger, stream = _capture()

    TurnLog(logger).context(_TURN_ID, [Message("system", "完整系统提示词")])

    rendered = stream.getvalue()
    assert "完整上下文（详细模式）:" in rendered
    assert "完整系统提示词" in rendered
    assert "Message(" in rendered


def test_state_and_tools_render_readable_sections() -> None:
    """执行状态与工具清单按主题分区，工具带版本坐标和说明。"""
    logger, stream = _capture()
    turn_log = TurnLog(logger)
    state = SimpleNamespace(
        iterations=2,
        inputs=[Message("user", "hi"), Message("assistant", "hello")],
        reply=None,
        endpoint_revision=12,
        uncompressed_history=(1, 2),
    )
    tool = BoundTool(
        binding_id="binding-1",
        name="read_file",
        ref=ToolRef("ghrah.read-file", "1.0.0", "read"),
        spec=ToolSpec("read", "读取工作区文件", {}),
    )

    turn_log.state(_TURN_ID, state)
    turn_log.tools(_TURN_ID, [tool])
    turn_log.tools(_TURN_ID, [])

    rendered = stream.getvalue()
    assert "📋 执行状态 │ turn=4f2a1b9c…  iteration=2  inputs=2" in rendered
    assert "│ 回复  未生成" in rendered
    assert "│ 端点代次  12" in rendered
    assert "│ 可见历史区间  1..2" in rendered
    assert "🧰 工具清单-装配侧清单" in rendered
    assert "│ turn=4f2a1b9c…  count=1" in rendered
    assert "│ 1. read_file  [ghrah.read-file@1.0.0/read]  ·  读取工作区文件" in rendered
    assert "│ 本轮没有可声明的工具" in rendered


def test_terminal_topics_use_icons_distinct_colors_and_error_red() -> None:
    """终端按主题加粗着色，告警沿用主题图标并转为红色。"""
    logger, stream = _capture(color=True)
    turn_log = TurnLog(logger)

    turn_log.model_requested(_TURN_ID, _CALL_ID, tool_count=1, message_count=4)
    turn_log.model_replied(_TURN_ID, _CALL_ID, 128)
    turn_log.tool_called(_CALL_ID, "read_file")
    turn_log.tool_returned(_CALL_ID, "read_file")
    turn_log.model_request_failed(_TURN_ID, _CALL_ID, "MODEL_TIMEOUT")

    rendered = stream.getvalue()
    assert "\x1b[96;1m📡 模型请求\x1b[0m │ 发送" in rendered
    assert "\x1b[92;1m💬 模型回复\x1b[0m │ 最终回复" in rendered
    assert "\x1b[93;1m🛠 工具调用\x1b[0m │ 调用" in rendered
    assert "\x1b[32;1m📦 工具结果\x1b[0m │ 返回" in rendered
    assert "\x1b[31;1m📡 模型请求\x1b[0m │ 请求失败" in rendered
    assert "messages=4  tools=1" in rendered


def test_file_style_stays_plain_and_failure_error_is_own_line() -> None:
    """持久样式保留来源且无颜色控制符，失败错误摘要独占续行。"""
    logger, stream = _capture()
    turn_log = TurnLog(logger)

    turn_log.turn_started(
        _TURN_ID,
        "agent-123456789",
        "branch-123456789",
        "delivery-123456789",
        resumed=False,
    )
    turn_log.turn_failed(_TURN_ID, "MODEL_TIMEOUT", "模型响应超时\n" + "详情" * 200)
    logger.info("普通日志保持原样")

    rendered = stream.getvalue()
    assert "\x1b[" not in rendered
    assert "INFO test.turn 🔄 轮次 │ 开始  turn=4f2a1b9c…" in rendered
    assert "resumed=false" in rendered
    failure_lines = [line for line in rendered.splitlines() if "失败  turn=" in line]
    assert len(failure_lines) == 1
    assert "ERROR test.turn 🔄 轮次 │ 失败" in failure_lines[0]
    assert "code=MODEL_TIMEOUT" in failure_lines[0]
    assert "error=" not in failure_lines[0]
    assert "│ 错误  模型响应超时 详情详情" in rendered
    assert "INFO test.turn 普通日志保持原样" in rendered
