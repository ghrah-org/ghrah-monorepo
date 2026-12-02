# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""agentic 引擎：保留适配器原生元数据（Responses 推理模型的跨轮重放）。"""

from __future__ import annotations

from ghrah.chat.content import ReasoningBlock, ToolCallBlock
from ghrah.chat.format import LLMResponse

from ghrah.subject.quality.engine.agent import AgentCheckEngine
from ghrah.subject.quality.engine.tools import PackageToolbox
from ghrah.subject.quality.models import Budget
from ghrah.subject.quality.task import build_task

from .domain_helpers import ScriptedLLM, all_pass_items, make_package, submit_call


async def test_assistant_metadata_is_preserved_for_next_turn(tmp_path) -> None:
    """AI 轮次必须带上 ``response_metadata``，否则 Responses 无法重放推理项。"""

    package = make_package(tmp_path / "pkg")
    task, facts = build_task(package=package)
    first = LLMResponse(
        content_blocks=[
            ReasoningBlock(reasoning="thinking"),
            ToolCallBlock(id="call-1", name="list_dir", arguments={"path": "."}),
        ],
        response_metadata={
            "responses_output": [
                {"type": "reasoning", "id": "rs_1", "content": []},
                {
                    "type": "function_call",
                    "call_id": "call-1",
                    "name": "list_dir",
                    "arguments": "{}",
                },
            ]
        },
    )
    engine = AgentCheckEngine(
        llm=ScriptedLLM([first, submit_call(all_pass_items())]),
        toolbox=PackageToolbox(package),
    )

    await engine.run(task=task, facts=facts, budget=Budget())

    second_turn_messages = engine._llm.seen_messages[-1]
    assistant = next(message for message in second_turn_messages if message.role == "ai")
    assert assistant.metadata["responses_output"][0]["id"] == "rs_1"
    # 推理块本身也要保留，便于非 Responses 适配器展示。
    assert any(block.type == "reasoning" for block in assistant.content_blocks)
