import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from ghrah.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.model_tool_wire import (
    read_responses_calls,
    responses_dialogue,
)
from ghrah.legacy.chat.actor import (
    Message,
    ModelError,
)
from ghrah.legacy.chat.content import ContentBlock
from ghrah_subject.agent_runtime.endpoint_options import RESPONSES
from ghrah_subject.agent_runtime.models import EndpointModel


def test_responses_dialogue_keeps_tool_history_and_instructions():
    inputs = (
        Message("system", "先查再答"),
        Message("user", "读取目录"),
        ToolCall("call_a", "list_directory", {"path": "."}, "我来查看目录"),
        ToolCall("call_b", "branch_info", {}),
        ToolResult("call_a", {"entries": ["a.txt"]}),
        ToolResult("call_b", {"error": "ABILITY_DENIED"}),
        Message("assistant", "已完成"),
    )
    dialogue, instructions = responses_dialogue(inputs)
    assert instructions == "先查再答"
    assert dialogue == [
        {"role": "user", "content": "读取目录"},
        {"role": "assistant", "content": "我来查看目录"},
        {
            "type": "function_call",
            "call_id": "call_a",
            "name": "list_directory",
            "arguments": '{"path":"."}',
        },
        {"type": "function_call", "call_id": "call_b", "name": "branch_info", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_a", "output": '{"entries":["a.txt"]}'},
        {
            "type": "function_call_output",
            "call_id": "call_b",
            "output": '{"error":"ABILITY_DENIED"}',
        },
        {"role": "assistant", "content": "已完成"},
    ]


def test_read_responses_calls_attaches_visible_text_to_first_call():
    calls = read_responses_calls(
        {
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "先调研"}]},
                {
                    "type": "function_call",
                    "call_id": "call_a",
                    "name": "branch_info",
                    "arguments": "{}",
                },
                {
                    "type": "function_call",
                    "call_id": "call_b",
                    "name": "describe_tool",
                    "arguments": "{}",
                },
            ]
        }
    )
    assert [(call.call_id, call.visible_text) for call in calls] == [
        ("call_a", "先调研"),
        ("call_b", ""),
    ]


def test_read_responses_calls_rejects_non_json_arguments():
    try:
        read_responses_calls(
            {
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_a",
                        "name": "branch_info",
                        "arguments": "{",
                    }
                ]
            }
        )
    except ModelError as exc:
        assert exc.code == "INVALID_MODEL_OUTPUT"
    else:
        raise AssertionError("应拒绝非 JSON 的函数参数")


async def test_responses_endpoint_sends_flat_tools_and_returns_calls():
    seen = []

    @asynccontextmanager
    async def post(url, *, json, **_kwargs):
        seen.append((url, json))
        result = {
            "status": "completed",
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "先查询"}]},
                {
                    "type": "function_call",
                    "call_id": "call_a",
                    "name": "branch_info",
                    "arguments": "{}",
                },
            ],
            "usage": {"input_tokens": 12, "output_tokens": 4},
        }
        yield SimpleNamespace(status=200, json=AsyncMock(return_value=result))

    model = object.__new__(EndpointModel)
    model.session = SimpleNamespace(post=post)
    model.model = "test-model"
    model.url = "https://example.test/v1/responses"
    model.headers = model.query = model.timeout = model.token_limits = None
    model.parameters = {}
    model.format = RESPONSES
    model.supports_tool_calls = True
    reply = await model.generate_tool_step(
        (Message("system", "系统"), Message("user", "读取分支")),
        ({"name": "branch_info", "description": "查看分支", "parameters": {"type": "object"}},),
        None,
        AsyncMock(),
    )
    assert reply.error is None and reply.text is None
    assert [(call.call_id, call.name, call.visible_text) for call in reply.tool_calls] == [
        ("call_a", "branch_info", "先查询")
    ]
    _, body = seen[0]
    assert body["input"] == [{"role": "user", "content": "读取分支"}]
    assert body["instructions"] == "系统"
    assert body["tools"] == [
        {
            "type": "function",
            "name": "branch_info",
            "description": "查看分支",
            "parameters": {"type": "object"},
        }
    ]
    assert json.dumps(reply.tool_calls[0].arguments) == "{}"
    await model.generate_tool_step(
        (
            Message("user", "读取分支"),
            *reply.tool_calls,
            ToolResult("call_a", {"name": "main"}),
            Message("user", "继续"),
        ),
        (),
        None,
        AsyncMock(),
    )
    followup = seen[1][1]["input"]
    assert followup[1] == {"role": "assistant", "content": "先查询"}
    assert followup[2]["type"] == "function_call"
    assert followup[3]["type"] == "function_call_output"
    assert followup[4] == {"role": "user", "content": "继续"}


def test_responses_large_arguments_and_results_round_trip():
    payload = {"body": "正文" * 40000}
    calls = read_responses_calls(
        {
            "output": [
                {
                    "type": "function_call",
                    "call_id": "large",
                    "name": "write_file",
                    "arguments": json.dumps(payload, ensure_ascii=False),
                }
            ]
        }
    )
    dialogue, _ = responses_dialogue((*calls, ToolResult("large", payload)))
    assert json.loads(dialogue[0]["arguments"]) == payload
    assert json.loads(dialogue[1]["output"]) == payload


async def test_responses_tool_step_aligns_assets_with_source_messages():
    seen = []

    @asynccontextmanager
    async def post(url, *, json, **_kwargs):
        seen.append((url, json))
        result = {
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "已读取"}]}],
            "usage": {"input_tokens": 12, "output_tokens": 4},
        }
        yield SimpleNamespace(status=200, json=AsyncMock(return_value=result))

    model = object.__new__(EndpointModel)
    model.session = SimpleNamespace(post=post)
    model.model = "test-model"
    model.url = "https://example.test/v1/responses"
    model.headers = model.query = model.timeout = model.token_limits = None
    model.parameters = {}
    model.format = RESPONSES
    model.supports_tool_calls = True
    model.supports_vision = None
    inputs = (
        Message("system", "系统"),
        Message("user", "请看附件", (ContentBlock("text", "请看附件"),)),
        ToolCall("call_a", "read_file", {"file_path": "README.md"}, "我先读取文件"),
        ToolCall("call_b", "search_files", {"path": ".", "pattern": "TODO"}),
        ToolResult("call_a", {"error": "TOOL_UNAVAILABLE"}),
        ToolResult("call_b", {"error": "TOOL_UNAVAILABLE"}),
    )
    reply = await model.generate_tool_step(
        inputs,
        ({"name": "read_file", "description": "读取文件", "parameters": {"type": "object"}},),
        "token",
        AsyncMock(),
    )
    assert reply.error is None
    assert reply.text == "已读取"
    _, body = seen[0]
    assert body["input"] == [
        {"role": "user", "content": [{"type": "input_text", "text": "请看附件"}]},
        {"role": "assistant", "content": "我先读取文件"},
        {
            "type": "function_call",
            "call_id": "call_a",
            "name": "read_file",
            "arguments": '{"file_path":"README.md"}',
        },
        {
            "type": "function_call",
            "call_id": "call_b",
            "name": "search_files",
            "arguments": '{"path":".","pattern":"TODO"}',
        },
        {
            "type": "function_call_output",
            "call_id": "call_a",
            "output": '{"error":"TOOL_UNAVAILABLE"}',
        },
        {
            "type": "function_call_output",
            "call_id": "call_b",
            "output": '{"error":"TOOL_UNAVAILABLE"}',
        },
    ]
