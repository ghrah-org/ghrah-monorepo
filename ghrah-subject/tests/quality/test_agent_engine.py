# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""agentic 引擎：工具循环、提交契约、预算与失败路径（全部脚本化，不调模型）。"""

from __future__ import annotations

import pytest
from ghrah.chat.content import TextBlock, ToolCallBlock
from ghrah.chat.format import LLMResponse

from ghrah.subject.quality.engine.agent import AgentCheckEngine
from ghrah.subject.quality.engine.tools import PackageToolbox
from ghrah.subject.quality.errors import (
    QualityBudgetExceededError,
    QualityEngineError,
)
from ghrah.subject.quality.models import Budget, Severity
from ghrah.subject.quality.task import build_task

from .domain_helpers import ScriptedLLM, all_pass_items, make_package, submit_call


def _setup(tmp_path):
    package = make_package(tmp_path / "pkg")
    task, facts = build_task(package=package)
    return package, task, facts


def _engine(package, responses, **kwargs):
    return AgentCheckEngine(
        llm=ScriptedLLM(responses),
        toolbox=PackageToolbox(package),
        **kwargs,
    )


async def test_tool_loop_then_submit(tmp_path):
    package, task, facts = _setup(tmp_path)
    read_call = LLMResponse(
        content_blocks=[
            ToolCallBlock(
                id="call-1",
                name="read_file",
                arguments={"path": "skills/demo-guide/SKILL.md", "limit": 200},
            )
        ]
    )
    engine = _engine(package, [read_call, submit_call(all_pass_items())])
    events: list[str] = []

    outcome = await engine.run(
        task=task,
        facts=facts,
        budget=Budget(),
        on_event=lambda event: events.append(event.kind),
    )

    assert [item.id for item in outcome.items] == ["S1", "S2", "S3", "S4", "S6", "S7"]
    assert outcome.engine.turns == 2
    assert outcome.engine.tool_calls == 2
    assert outcome.engine.model == "scripted"
    assert events == ["turn", "tool", "turn"]

    tool_names = {schema["function"]["name"] for schema in engine._llm.seen_tools}
    assert tool_names == {"read_file", "list_dir", "grep", "submit_findings"}
    # 工具结果必须真的回灌给模型（否则下一轮它看不到内容）。
    transcript = engine._llm.seen_messages[-1]
    assert any(
        getattr(block, "type", "") == "tool_result"
        for msg in transcript
        for block in msg.content_blocks
    )


async def test_tool_call_budget_is_enforced(tmp_path):
    package, task, facts = _setup(tmp_path)
    calls = [
        LLMResponse(
            content_blocks=[ToolCallBlock(id=f"c{index}", name="list_dir", arguments={"path": "."})]
        )
        for index in range(3)
    ]
    engine = _engine(package, calls)

    with pytest.raises(QualityBudgetExceededError, match="工具调用超预算"):
        await engine.run(task=task, facts=facts, budget=Budget(max_tool_calls=1))


async def test_turn_budget_is_enforced(tmp_path):
    package, task, facts = _setup(tmp_path)
    calls = [
        LLMResponse(content_blocks=[ToolCallBlock(id="c", name="list_dir", arguments={})]),
        LLMResponse(content_blocks=[ToolCallBlock(id="c", name="list_dir", arguments={})]),
    ]
    engine = _engine(package, calls)

    with pytest.raises(QualityBudgetExceededError, match="轮次超预算"):
        await engine.run(task=task, facts=facts, budget=Budget(max_turns=1))


async def test_model_without_submission_fails(tmp_path):
    package, task, facts = _setup(tmp_path)
    engine = _engine(package, [])

    with pytest.raises(QualityEngineError, match="未提交"):
        await engine.run(task=task, facts=facts, budget=Budget())


async def test_invalid_submission_is_rejected(tmp_path):
    package, task, facts = _setup(tmp_path)
    bad = LLMResponse(
        content_blocks=[
            ToolCallBlock(
                id="call-submit",
                name="submit_findings",
                arguments={
                    "items": [
                        {
                            "id": "S1",
                            "severity": "critical",  # 枚举外的严重级
                            "status": "pass",
                            "detail": "x",
                            "location": "skills/demo-guide/SKILL.md:1",
                        }
                    ]
                },
            )
        ]
    )
    engine = _engine(package, [bad, bad])

    with pytest.raises(QualityEngineError, match="提交格式不合法"):
        await engine.run(task=task, facts=facts, budget=Budget())


async def test_model_error_is_wrapped(tmp_path):
    package, task, facts = _setup(tmp_path)

    class ExplodingLLM:
        model = "boom"

        def configure_tools(self, tools):
            self.tools = tools

        async def generate(self, messages, tools=None):
            raise RuntimeError("connection reset")

    engine = AgentCheckEngine(llm=ExplodingLLM(), toolbox=PackageToolbox(package))
    with pytest.raises(QualityEngineError, match="模型调用失败"):
        await engine.run(task=task, facts=facts, budget=Budget())


async def test_trajectory_records_turns_and_tools(tmp_path):
    package, task, facts = _setup(tmp_path)
    records: list[dict] = []
    read_call = LLMResponse(
        content_blocks=[ToolCallBlock(id="c", name="grep", arguments={"pattern": "description"})]
    )
    engine = _engine(
        package,
        [read_call, submit_call(all_pass_items())],
        trajectory=records.append,
    )

    await engine.run(task=task, facts=facts, budget=Budget())

    kinds = {record.get("tool") for record in records if "tool" in record}
    assert "grep" in kinds
    assert any("turn" in record for record in records)


async def test_submission_carries_severity_from_model(tmp_path):
    package, task, facts = _setup(tmp_path)
    items = all_pass_items()
    items[1] = items[1].model_copy(
        update={"severity": Severity.WARN, "status": "fail", "detail": "缺 when-not-to-use"}
    )
    engine = _engine(package, [submit_call(items)])

    outcome = await engine.run(task=task, facts=facts, budget=Budget())

    s2 = next(item for item in outcome.items if item.id == "S2")
    assert s2.severity is Severity.WARN
    assert s2.status == "fail"


async def test_empty_text_block_does_not_break_loop(tmp_path):
    package, task, facts = _setup(tmp_path)
    engine = _engine(
        package,
        [LLMResponse(content_blocks=[TextBlock(text="")]), submit_call(all_pass_items())],
    )

    outcome = await engine.run(task=task, facts=facts, budget=Budget())
    assert len(outcome.items) == 6
