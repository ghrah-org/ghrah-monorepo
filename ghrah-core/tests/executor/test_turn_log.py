"""轮次主题日志的渲染、摘要与详细模式测试。"""

from __future__ import annotations

import asyncio
import io
import logging
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import BoundTool, ToolRef, ToolSpec
from ghrah.legacy.ability.system_entries import END_TASK
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service import tool_service
from ghrah.legacy.agents.service.turn_log import TurnLog
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import TurnControlCommand
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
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


def test_context_defaults_to_composition_only() -> None:
    """默认只记录组成和数量，最近一条输入也不能泄漏正文。"""
    logger, stream = _capture()
    inputs = [
        Message("system", "你是助手 " * 40),
        Message("user", "帮我检查模板"),
        ToolCall("call-1", "read_file", {"path": "template.py"}, ""),
        ToolResult("call-1", "ok"),
    ]

    TurnLog(logger).context(_TURN_ID, inputs)

    rendered = stream.getvalue()
    assert "🧠 inputs │ 上下文  turn=4f2a1b9c…  messages=4" in rendered
    assert "│ 组成  system=1  user=1  tool_call=1  tool_result=1" in rendered
    assert "ok" not in rendered and "帮我检查模板" not in rendered
    assert "你是助手" not in rendered
    assert "template.py" not in rendered
    assert "\x1b[" not in rendered


def test_verbose_mode_excludes_credentials_and_structured_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """详细模式仅展示普通文本，不展开参数、回执、密钥或认证头。"""
    monkeypatch.setenv("GHRAH_TURN_LOG_VERBOSE", "1")
    logger, stream = _capture()
    log = TurnLog(logger)
    log.context(
        _TURN_ID,
        [
            Message("system", "可见的系统提示"),
            Message("user", "Authorization: Bearer hidden-header"),
            Message("assistant", '{"api_key":"hidden-key"}'),
            Message("user", "https://user:hidden-url@example.com/"),
            ToolCall("call", "read", {"value": "hidden-arg"}),
            ToolResult("call", "hidden-result"),
        ],
    )
    log.model_receipt_error(_TURN_ID, _CALL_ID, "MODEL_FAILED: hidden-error")
    rendered = stream.getvalue()
    assert "可见的系统提示" in rendered
    assert "hidden" not in rendered and "code=UNKNOWN" in rendered


def test_state_and_tools_render_readable_sections() -> None:
    """状态与清单分别记录计数，排除说明及配置正文。"""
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
    assert (
        "📋 执行状态 │ 检查点  turn=4f2a1b9c…  iteration=2  inputs=2  has_reply=false" in rendered
    )
    assert "🧰 工具清单 │ 声明  turn=4f2a1b9c…  count=1" in rendered
    assert "count=0" in rendered
    assert "读取工作区文件" not in rendered and "hello" not in rendered


def test_terminal_topics_use_icons_distinct_colors_and_error_red() -> None:
    """终端按主题加粗着色，告警沿用主题图标并转为红色。"""
    logger, stream = _capture(color=True)
    turn_log = TurnLog(logger)

    turn_log.model_requested(_TURN_ID, _CALL_ID, tool_count=1, message_count=4)
    turn_log.model_replied(_TURN_ID, _CALL_ID, 128)
    turn_log.tool_called(_CALL_ID, "read_file", turn_id=_TURN_ID)
    turn_log.tool_returned(_CALL_ID, "read_file", turn_id=_TURN_ID)
    turn_log.model_request_failed(_TURN_ID, _CALL_ID, "MODEL_TIMEOUT")

    rendered = stream.getvalue()
    assert "\x1b[96;1m📡 模型请求\x1b[0m │ 发送" in rendered
    assert "\x1b[92;1m💬 模型回复\x1b[0m │ 最终回复" in rendered
    assert "\x1b[93;1m🛠 工具调用\x1b[0m │ 调用" in rendered
    assert "\x1b[32;1m📦 工具结果\x1b[0m │ 返回" in rendered
    assert "\x1b[31;1m📡 模型请求\x1b[0m │ 请求失败" in rendered
    assert "messages=4  tools=1" in rendered


def test_file_style_stays_plain_and_failure_only_logs_code() -> None:
    """持久样式保留来源且无颜色控制符，失败时只记错误码。"""
    logger, stream = _capture()
    turn_log = TurnLog(logger)

    turn_log.turn_started(
        _TURN_ID,
        "agent-123456789",
        "branch-123456789",
        "delivery-123456789",
        resumed=False,
    )
    turn_log.turn_failed(_TURN_ID, "MODEL_TIMEOUT")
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
    assert "│ 错误" not in rendered
    assert "INFO test.turn 普通日志保持原样" in rendered


_LOGGER = "ghrah.legacy.agents.service.turn_service"
_DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")
_INFO = ToolRef("ghrah.core", "0.1.0", "branch_info")


@pytest.fixture(autouse=True)
def _summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GHRAH_TURN_LOG_VERBOSE", raising=False)


@contextmanager
def _runtime(path, *, limit=-1, tool=False):
    template = AgentTemplate("worker", system_prompt="保密提示", max_iterations=limit)
    with (
        open_core(path, templates=(template,)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("助手", "worker").agent_id
        core.abilities.grant(agent, _DIALOGUE)
        if tool:
            core.abilities.grant(agent, _INFO)
            core.abilities.bind(agent, "read", _INFO)
        target = core.messages.default_target(agent)
        run = core.agents.attach_run(agent, "run")
        core.messages.accept_external("viewer", target, Submission("start", "保密输入"))
        yield core, run


def _control(core, turn, action):
    delivery = turn.delivery
    cmd = TurnControlCommand(
        delivery.branch_id,
        turn.turn_id,
        delivery.delivery_id,
        delivery.execution_generation,
        action,
        delivery.instance_id,
    )
    core.messages.controls.request(delivery.agent_id, cmd, action)


class _Text:
    supports_conversation = True

    async def step(self, inputs, tools):
        return "保密回复"


@pytest.fixture
def events(caplog):
    caplog.set_level(logging.INFO, logger=_LOGGER)

    def titles():
        return [
            record.ghrah_title.split()[0]
            for record in caplog.records
            if hasattr(record, "ghrah_title")
        ]

    return titles


async def test_real_retry_keeps_frozen_inputs_and_logs_each_attempt_once(
    tmp_path: Path, events, caplog
) -> None:
    """物理尝试各记一次，重试采用相同输入，终端与文件保留相同的事件。"""
    attempts = []

    class Model(_Text):
        async def step_for_turn(self, inputs, tools, call_id):
            attempts.append((inputs, call_id))
            if len(attempts) == 1:
                raise ConnectionError("Authorization: Bearer hidden")
            return "保密回复"

    logger = logging.getLogger(_LOGGER)
    stream = io.StringIO()
    path = tmp_path / "core.log"
    with (
        _runtime(tmp_path / "core.db") as (core, run),
        closing(logging.FileHandler(path, encoding="utf8")) as file,
    ):
        terminal = logging.StreamHandler(stream)
        for handler in (terminal, file):
            handler.setFormatter(CoreLogFormatter(color=handler is terminal, fmt=_FORMAT))
            logger.addHandler(handler)
        try:
            result = await core.run_next(run, Model())
        finally:
            logger.removeHandler(terminal)
            logger.removeHandler(file)
        assert result.reply.text == "保密回复"
    assert (
        len(attempts) == 2 and attempts[0][0] == attempts[1][0] and attempts[0][1] != attempts[1][1]
    )
    assert events() == [
        "开始",
        "检查点",
        "上下文",
        "声明",
        "发送",
        "请求失败",
        "上下文",
        "声明",
        "发送",
        "最终回复",
        "完成",
    ]
    plain = path.read_text()
    assert "\x1b[" not in plain and "\x1b[" in stream.getvalue()
    for output in (plain, stream.getvalue(), caplog.text):
        assert "保密" not in output and "hidden" not in output
        assert "MODEL_CONNECTION_LOST" in output and "retry=true" in output
        for _, call_id in attempts:
            assert output.count(call_id[:8]) == 2


@pytest.mark.parametrize("when", ["prepared", "dispatched", "answered"])
async def test_resume_only_logs_real_dispatches(tmp_path, events, when):
    """尚未派发、在途取消和已有回执三种恢复路径不能产生虚假的模型请求。"""
    calls = []

    class Model(_Text):
        async def step(self, inputs, tools):
            calls.append(inputs)
            if len(calls) == 1 and when == "answered":
                _control(core, claim.turn, "soft")
            if len(calls) == 1 and when == "dispatched":
                _control(core, claim.turn, "hard")
                signal.hard_pause()
                await asyncio.sleep(0)
            return "完成"

    with _runtime(tmp_path / "core.db") as (core, run):
        claim = core.messages.claim(run)
        signal = TurnSignal()
        if when == "prepared":
            asyncio.get_running_loop().call_soon(_control, core, claim.turn, "soft")
        paused = await core.run_claim(claim, Model(), signal)
        assert paused.delivery.state == "paused"
        _control(core, paused, "resume")
        resumed = await core.run_next(run, Model())
        assert resumed.reply.text == "完成"
    assert events().count("开始") == events().count("检查点") == 2
    assert events().count("发送") == len(calls) == (2 if when == "dispatched" else 1)
    assert events().count("恢复回执") == int(when == "answered")
    assert events().count("中断") == int(when == "dispatched")
    assert events().count("最终回复") == events().count("完成") == 1


@pytest.mark.parametrize("managed", [True, False])
async def test_real_tool_results_are_recorded_without_payloads(tmp_path, events, managed, caplog):
    class Model(_Text):
        managed_tool_calls = managed
        supports_tool_calls = True

        async def step_for_turn(self, inputs, tools, call_id):
            if isinstance(inputs[-1], ToolResult):
                return "保密回复"
            call = ToolCall("lookup", "read", {}, "保密工具正文")
            if managed:
                return MeteredReply(call_id, None, None, None, None, None, (call,))
            return call

    with _runtime(tmp_path / "core.db", tool=True) as (core, run):
        result = await core.run_next(run, Model())
        assert result.delivery.state == "completed", result.delivery.error
    assert events().count("调用") == events().count("返回") == 1
    assert events().count("工具回复") == 1
    assert events().count("计划批次") == events().count("批次完成") == int(managed)
    assert events().count("发送") == 2
    assert "保密" not in caplog.text


async def test_exhausted_budget_does_not_log_a_dispatch(tmp_path, events):
    with _runtime(tmp_path / "core.db", limit=0) as (core, run):
        result = await core.run_next(run, _Text())
        assert result.delivery.error == "TURN_BUDGET_EXHAUSTED"
    assert events() == ["开始", "检查点", "预算耗尽", "失败"]


async def test_receipt_diagnostic_is_preserved_but_never_logged(
    tmp_path, events, caplog, monkeypatch
):
    monkeypatch.setenv("GHRAH_TURN_LOG_VERBOSE", "true")

    class Model(_Text):
        async def step_for_turn(self, inputs, tools, call_id):
            return MeteredReply(
                call_id, None, None, None, "MODEL_FAILED", None, diagnostic="原始模型诊断"
            )

    with (
        _runtime(tmp_path / "core.db") as (core, run),
        patch.object(core.messages, "fail", wraps=core.messages.fail) as fail,
    ):
        result = await core.run_next(run, Model())
        assert result.delivery.error == "MODEL_FAILED"
        assert "原始模型诊断" in fail.call_args.kwargs["diagnostic"]
    assert events()[-2:] == ["回执错误", "失败"] and "请求失败" not in events()
    assert "原始模型诊断" not in caplog.text


async def test_cancellation_propagates_without_a_reply(tmp_path, events):
    entered = asyncio.Event()

    class Model(_Text):
        async def step(self, inputs, tools):
            entered.set()
            await asyncio.Event().wait()

    with _runtime(tmp_path / "core.db") as (core, run):
        task = asyncio.create_task(core.run_next(run, Model()))
        await asyncio.wait_for(entered.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert events()[-3:] == ["发送", "中断", "已取消"]
    assert "完成" not in events() and "失败" not in events()


async def test_logging_failure_cannot_change_delivery(tmp_path, events):
    with (
        _runtime(tmp_path / "core.db") as (core, run),
        patch.object(logging.getLogger(_LOGGER), "log", side_effect=OSError("disk full")) as write,
    ):
        result = await core.run_next(run, _Text())
        assert write.called
        assert result.reply.text == "保密回复" and result.delivery.state == "completed"
        assert await core.run_next(run, _Text()) is None


async def test_resuming_partial_batch_never_relogs_or_replays_returned_tool(tmp_path, events):
    """第一项收存后暂停，恢复只调用第二项，整个批次只完成一次。"""

    class Model(_Text):
        managed_tool_calls = supports_tool_calls = True

        async def step_for_turn(self, inputs, tools, call_id):
            if isinstance(inputs[-1], ToolResult):
                assert [item.call_id for item in inputs[-2:]] == ["one", "two"]
                return "完成"
            calls = tuple(ToolCall(key, "read", {}) for key in ("one", "two"))
            return MeteredReply(call_id, None, None, None, None, None, calls)

    original = tool_service.execute_invocation
    invoked = []

    async def pause_after_first(*args, **kwargs):
        result = await original(*args, **kwargs)
        invoked.append(result)
        if len(invoked) == 1:
            _control(core, claim.turn, "soft")
        return result

    with (
        _runtime(tmp_path / "core.db", tool=True) as (core, run),
        patch.object(tool_service, "execute_invocation", pause_after_first),
    ):
        claim = core.claim_next(run, 1)
        paused = await core.run_claim(claim, Model(), TurnSignal())
        assert paused.delivery.state == "paused"
        assert events().count("返回") == 1 and "批次完成" not in events()
        _control(core, paused, "resume")
        result = await core.run_claim(core.claim_next(run, 1), Model(), TurnSignal())
        assert result.reply.text == "完成"
    assert len(invoked) == events().count("调用") == events().count("返回") == 2
    assert events().count("工具回复") == 1
    assert events().count("计划批次") == events().count("批次完成") == 1


async def test_early_tool_completion_never_claims_remaining_batch_ran(tmp_path, events, caplog):
    """工具直接结算时，未执行的后续调用不能留下调用或批次完成记录。"""

    class Model(_Text):
        managed_tool_calls = supports_tool_calls = True

        async def step_for_turn(self, inputs, tools, call_id):
            calls = (
                ToolCall("end", "finish", {"summary": "私密结算"}),
                ToolCall("late", "read", {}),
            )
            return MeteredReply(call_id, None, None, None, None, None, calls)

    with _runtime(tmp_path / "core.db", tool=True) as (core, run):
        core.abilities.grant(run.agent_id, END_TASK)
        core.abilities.bind(run.agent_id, "finish", END_TASK)
        result = await core.run_claim(core.claim_next(run, 1), Model(), TurnSignal())
        assert result.reply.text == "私密结算"
    assert events()[-3:] == ["计划批次", "结束轮次", "由工具结算"]
    assert "私密结算" not in caplog.text and "late" not in caplog.text
