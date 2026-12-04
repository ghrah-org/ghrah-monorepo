# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""agentic 引擎：submit_findings 的参数纠错与错误可读性。"""

from __future__ import annotations

import json

import pytest
from ghrah.chat.content import ToolCallBlock
from ghrah.chat.format import LLMResponse

from ghrah.subject.quality.engine.agent import AgentCheckEngine
from ghrah.subject.quality.engine.tools import PackageToolbox
from ghrah.subject.quality.errors import QualityEngineError
from ghrah.subject.quality.models import Budget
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


def _bad_submit() -> LLMResponse:
    """枚举外的严重级：pydantic 会给出 ``items.0.severity`` 错误。"""

    item = {
        "id": "S1",
        "severity": "critical",
        "status": "pass",
        "detail": "x",
        "location": "skills/demo-guide/SKILL.md:1",
    }
    return LLMResponse(
        content_blocks=[
            ToolCallBlock(
                id="call-submit",
                name="submit_findings",
                arguments={"items": [item]},
            )
        ]
    )


async def test_invalid_submission_is_retried_with_error_feedback(tmp_path) -> None:
    """第一次参数不合法：把校验错误回灌给模型，第二次合法提交即成功。"""

    package, task, facts = _setup(tmp_path)
    engine = _engine(package, [_bad_submit(), submit_call(all_pass_items())])

    outcome = await engine.run(task=task, facts=facts, budget=Budget())

    assert len(outcome.items) == 6
    # 第二轮上下文里能看到失败的提交结果（模型据此纠错）。
    tool_messages = [message for message in engine._llm.seen_messages[-1] if message.role == "tool"]
    payload = json.loads(tool_messages[0].content_blocks[0].content)
    assert payload["ok"] is False
    assert "items.0.severity" in payload["error"]


async def test_uppercase_enum_values_are_normalised(tmp_path) -> None:
    """枚举大小写偏差（HIGH / Pass）不应让提交失败。"""

    package, task, facts = _setup(tmp_path)
    items = [
        {
            "id": item.id,
            "severity": str(item.severity).upper(),
            "status": "Pass",
            "detail": item.detail,
            "location": item.location,
            "evidence": list(item.evidence),
        }
        for item in all_pass_items()
    ]
    response = LLMResponse(
        content_blocks=[
            ToolCallBlock(id="call-submit", name="submit_findings", arguments={"items": items})
        ]
    )
    engine = _engine(package, [response])

    outcome = await engine.run(task=task, facts=facts, budget=Budget())

    assert [item.id for item in outcome.items] == ["S1", "S2", "S3", "S4", "S6", "S7"]
    assert all(item.status == "pass" for item in outcome.items)


async def test_repeated_invalid_submissions_keep_the_error_detail(tmp_path) -> None:
    """连续两次不合法才失败，错误信息必须带字段位置。"""

    package, task, facts = _setup(tmp_path)
    engine = _engine(package, [_bad_submit(), _bad_submit()])

    with pytest.raises(QualityEngineError, match="items.0.severity"):
        await engine.run(task=task, facts=facts, budget=Budget())


async def test_submit_arguments_are_recorded_in_trajectory(tmp_path) -> None:
    """提交参数要进轨迹，失败后能复盘模型到底发了什么。"""

    package, task, facts = _setup(tmp_path)
    records: list[dict] = []
    engine = _engine(
        package,
        [_bad_submit(), submit_call(all_pass_items())],
        trajectory=records.append,
    )

    await engine.run(task=task, facts=facts, budget=Budget())

    submits = [record for record in records if record.get("tool") == "submit_findings"]
    assert submits
    assert "items" in submits[0]["arguments"]


async def test_partial_submission_is_rejected_with_details(tmp_path) -> None:
    """少交/多交检查项都要报出具体差异（而不是等到报告自检才失败）。"""

    package, task, facts = _setup(tmp_path)
    partial = [
        {
            "id": item.id,
            "severity": str(item.severity),
            "status": "pass",
            "detail": item.detail,
            "location": item.location,
        }
        for item in all_pass_items()[:5]
    ]
    response = LLMResponse(
        content_blocks=[
            ToolCallBlock(id="call-submit", name="submit_findings", arguments={"items": partial})
        ]
    )
    engine = _engine(package, [response, response])

    with pytest.raises(QualityEngineError, match="缺少"):
        await engine.run(task=task, facts=facts, budget=Budget())
