# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""真实 ``AgentCheckEngine`` + 真实 ``OpenAIChatClient`` + 桩 HTTP 传输的端到端测试。

与 ``test_agent_engine.py`` 的脚本化模型不同，这里走完整的 OpenAI wire 编解码：
``tools`` / ``tool_choice``、工具调用回灌、token 用量累加、HTTP 错误、取消传播，以及
``openai.responses`` 的原始输出项（含加密推理）跨轮回放。网络只在 ``httpx.MockTransport``
处被截获，不发真实请求。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from ghrah.subject.quality.engine.agent import AgentCheckEngine
from ghrah.subject.quality.engine.openai import (
    CHAT_COMPLETIONS,
    RESPONSES,
    OpenAIChatClient,
)
from ghrah.subject.quality.engine.tools import PackageToolbox
from ghrah.subject.quality.errors import QualityEngineError
from ghrah.subject.quality.models import Budget
from ghrah.subject.quality.task import build_task

from .domain_helpers import all_pass_items, make_package

Handler = Callable[[httpx.Request], Any]


def _setup(tmp_path: Path) -> tuple[Path, Any, Any]:
    package = make_package(tmp_path / "pkg")
    task, facts = build_task(package=package)
    return package, task, facts


def _client(
    handler: Handler,
    *,
    api_format: str = CHAT_COMPLETIONS,
    model: str = "gpt-quality-test",
) -> OpenAIChatClient:
    return OpenAIChatClient(
        base_url="https://llm.example/v1",
        api_key="sk-quality-secret",
        model=model,
        api_format=api_format,
        temperature=0.0,
        timeout_s=5.0,
        http_transport=httpx.MockTransport(handler),
    )


def _submit_arguments() -> str:
    items = [item.model_dump(mode="json") for item in all_pass_items()]
    return json.dumps({"items": items}, ensure_ascii=False)


def _chat_tool_call(
    call_id: str,
    name: str,
    arguments: str,
    *,
    prompt_tokens: int,
    completion_tokens: int,
) -> dict[str, Any]:
    return {
        "id": f"chatcmpl-{call_id}",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": arguments},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


async def test_real_agent_loop_over_chat_completions_tool_loop_and_usage(tmp_path: Path) -> None:
    """真实引擎经真实客户端完成 read_file → submit_findings 两轮并累加 token。"""

    package, task, facts = _setup(tmp_path)
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://llm.example/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-quality-secret"
        payload = json.loads(request.content.decode("utf-8"))
        requests.append(payload)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_chat_tool_call(
                    "call-read-1",
                    "read_file",
                    json.dumps({"path": "skills/demo-guide/SKILL.md", "limit": 200}),
                    prompt_tokens=11,
                    completion_tokens=4,
                ),
            )
        return httpx.Response(
            200,
            json=_chat_tool_call(
                "call-submit-1",
                "submit_findings",
                _submit_arguments(),
                prompt_tokens=13,
                completion_tokens=9,
            ),
        )

    engine = AgentCheckEngine(llm=_client(handler), toolbox=PackageToolbox(package))
    outcome = await engine.run(task=task, facts=facts, budget=Budget())

    assert [item.id for item in outcome.items] == ["S1", "S2", "S3", "S4", "S6", "S7"]
    assert all(str(item.status) == "pass" for item in outcome.items)
    assert outcome.engine.kind == "agent"
    assert outcome.engine.model == "gpt-quality-test"
    assert outcome.engine.turns == 2
    assert outcome.engine.tool_calls == 2
    assert (outcome.engine.input_tokens, outcome.engine.output_tokens) == (24, 13)

    assert len(requests) == 2
    first = requests[0]
    assert first["stream"] is False
    assert first["tool_choice"] == "auto"
    assert {tool["function"]["name"] for tool in first["tools"]} == {
        "read_file",
        "list_dir",
        "grep",
        "submit_findings",
    }
    assert [message["role"] for message in first["messages"]] == ["system", "user"]
    assert all(tool["type"] == "function" for tool in first["tools"])

    second = requests[1]
    assert [message["role"] for message in second["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]
    assistant = second["messages"][2]
    assert assistant["tool_calls"][0]["id"] == "call-read-1"
    assert assistant["tool_calls"][0]["function"]["name"] == "read_file"
    tool_result = second["messages"][3]
    assert tool_result["tool_call_id"] == "call-read-1"
    assert "# Demo Guide" in tool_result["content"]


async def test_real_agent_loop_over_responses_replays_opaque_output_items(tmp_path: Path) -> None:
    """Responses 模式把推理与 function_call 原始输出项跨轮原样回放给模型。"""

    package, task, facts = _setup(tmp_path)
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://llm.example/v1/responses"
        payload = json.loads(request.content.decode("utf-8"))
        requests.append(payload)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json={
                    "id": "resp-1",
                    "status": "completed",
                    "output": [
                        {
                            "type": "reasoning",
                            "id": "rs-1",
                            "summary": [{"type": "summary_text", "text": "先读主 skill 正文"}],
                            "encrypted_content": "opaque-reasoning-1",
                        },
                        {
                            "type": "function_call",
                            "id": "fc-1",
                            "call_id": "call-read-r",
                            "name": "read_file",
                            "arguments": json.dumps(
                                {"path": "skills/demo-guide/SKILL.md", "limit": 200}
                            ),
                        },
                    ],
                    "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "resp-2",
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "id": "fc-2",
                        "call_id": "call-submit-r",
                        "name": "submit_findings",
                        "arguments": _submit_arguments(),
                    }
                ],
                "usage": {"input_tokens": 20, "output_tokens": 8, "total_tokens": 28},
            },
        )

    engine = AgentCheckEngine(
        llm=_client(handler, api_format=RESPONSES), toolbox=PackageToolbox(package)
    )
    outcome = await engine.run(task=task, facts=facts, budget=Budget())

    assert [item.id for item in outcome.items] == ["S1", "S2", "S3", "S4", "S6", "S7"]
    assert outcome.engine.turns == 2
    assert outcome.engine.tool_calls == 2
    assert (outcome.engine.input_tokens, outcome.engine.output_tokens) == (30, 13)
    assert len(requests) == 2

    first = requests[0]
    assert first["stream"] is False
    assert first["tool_choice"] == "auto"
    assert isinstance(first["instructions"], str)
    assert "质检" in first["instructions"] or "能力包" in first["instructions"]
    assert first["input"][0]["role"] == "user"
    assert "text" not in first["tools"][0]
    assert {tool["name"] for tool in first["tools"]} >= {"read_file", "submit_findings"}
    assert all(tool["type"] == "function" for tool in first["tools"])

    second = requests[1]
    assert isinstance(second["instructions"], str)
    items = second["input"]
    assert [item.get("type", item.get("role")) for item in items] == [
        "user",
        "reasoning",
        "function_call",
        "function_call_output",
    ]
    reasoning = items[1]
    assert reasoning["encrypted_content"] == "opaque-reasoning-1"
    assert reasoning["summary"][0]["text"] == "先读主 skill 正文"
    replayed_call = items[2]
    assert (replayed_call["id"], replayed_call["call_id"]) == ("fc-1", "call-read-r")
    tool_output = items[3]
    assert tool_output["call_id"] == "call-read-r"
    assert "# Demo Guide" in tool_output["output"]


async def test_real_client_http_error_propagates_as_engine_error_without_retry(
    tmp_path: Path,
) -> None:
    """模型端点返回 429 时引擎直接报带状态码的错误，不重试、不伪造结论。"""

    package, task, facts = _setup(tmp_path)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            429, text='{"error": {"message": "rate limited", "type": "rate_limit_error"}}'
        )

    engine = AgentCheckEngine(llm=_client(handler), toolbox=PackageToolbox(package))

    with pytest.raises(QualityEngineError, match=r"HTTP 429.*rate limited"):
        await engine.run(task=task, facts=facts, budget=Budget())
    assert len(calls) == 1


async def test_real_client_transport_error_propagates_without_retry(tmp_path: Path) -> None:
    """连接层抛 httpx 错误时转成 QualityEngineError，且只尝试一次。"""

    package, task, facts = _setup(tmp_path)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectError("connection refused", request=request)

    engine = AgentCheckEngine(llm=_client(handler), toolbox=PackageToolbox(package))

    with pytest.raises(QualityEngineError, match="模型请求失败: ConnectError"):
        await engine.run(task=task, facts=facts, budget=Budget())
    assert len(calls) == 1


async def test_real_client_cancellation_propagates_and_stops_in_flight_request(
    tmp_path: Path,
) -> None:
    """取消检查任务时 CancelledError 穿透引擎与 httpx 客户端，不吞成失败结论。"""

    package, task, facts = _setup(tmp_path)
    started = asyncio.Event()
    finished = asyncio.Event()
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 预期不完成
        nonlocal calls
        calls += 1
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            finished.set()
        return httpx.Response(200, json={})

    engine = AgentCheckEngine(llm=_client(handler), toolbox=PackageToolbox(package))
    run_task = asyncio.create_task(engine.run(task=task, facts=facts, budget=Budget(timeout_s=20)))

    await asyncio.wait_for(started.wait(), timeout=5)
    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run_task
    await asyncio.wait_for(finished.wait(), timeout=5)
    assert calls == 1
