# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ghrah.chat.content import (
    AudioBlock,
    ErrorBlock,
    FileBlock,
    ImageBlock,
    ReasoningBlock,
    TextBlock,
    ToolCallBlock,
    VideoBlock,
)
from ghrah.chat.format import LLMResponse
from ghrah.chat.format.deepseek import DeepSeekFormat
from ghrah.chat.format.openai import OpenAIFormat
from ghrah.chat.message import ChatMessage
from ghrah.core.config import ModelOverrides


def _make_openai_response(
    content: str = "Hello",
    tool_calls: list[Any] | None = None,
    reasoning_content: str | None = None,
    usage: Any = None,
    model: str = "gpt-4o",
    finish_reason: str = "stop",
) -> SimpleNamespace:
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    if reasoning_content:
        message.reasoning_content = reasoning_content
    choice = SimpleNamespace(message=message, finish_reason=finish_reason)
    resp_usage = usage or SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return SimpleNamespace(choices=[choice], model=model, usage=resp_usage)


def _make_tool_call(
    id: str = "c1", name: str = "read", args: str = '{"path":"/tmp"}'
) -> SimpleNamespace:
    return SimpleNamespace(id=id, function=SimpleNamespace(name=name, arguments=args))


class TestOpenAIFormatInit:
    def test_default_params(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        assert fmt.model == "gpt-4o"
        assert fmt._temperature == 0.7
        assert fmt._max_tokens is None
        assert fmt._top_p is None

    def test_custom_params(self) -> None:
        fmt = OpenAIFormat(
            model="gpt-4",
            api_key="sk-test",
            temperature=0.5,
            max_tokens=100,
            top_p=0.9,
        )
        assert fmt.model == "gpt-4"
        assert fmt._api_key == "sk-test"
        assert fmt._temperature == 0.5
        assert fmt._max_tokens == 100
        assert fmt._top_p == 0.9


class TestOpenAIFormatApplyModelOverrides:
    def test_apply_temperature(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        fmt.apply_model_overrides(ModelOverrides(temperature=0.1))
        assert fmt._temperature == 0.1

    def test_apply_max_tokens(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        fmt.apply_model_overrides(ModelOverrides(max_tokens=999))
        assert fmt._max_tokens == 999

    def test_apply_top_p(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        fmt.apply_model_overrides(ModelOverrides(top_p=0.5))
        assert fmt._top_p == 0.5

    def test_apply_top_k(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        fmt.apply_model_overrides(ModelOverrides(top_k=40))
        assert fmt._top_k == 40

    def test_apply_none_fields_unchanged(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o", temperature=0.5, max_tokens=100)
        fmt.apply_model_overrides(ModelOverrides(top_p=0.8))
        assert fmt._temperature == 0.5
        assert fmt._max_tokens == 100
        assert fmt._top_p == 0.8

    def test_apply_empty_overrides(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o", temperature=0.5)
        fmt.apply_model_overrides(ModelOverrides())
        assert fmt._temperature == 0.5


class TestFormatMessagesTextOnly:
    def test_system_user_ai(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        messages = [
            ChatMessage.system(text="You are helpful"),
            ChatMessage.user(text_or_blocks="hello"),
            ChatMessage.ai(text="hi"),
        ]
        result = fmt._format_messages(messages)
        assert len(result) == 3
        assert result[0] == {"role": "system", "content": "You are helpful"}
        assert result[1] == {"role": "user", "content": "hello"}
        assert result[2] == {"role": "assistant", "content": "hi"}

    def test_ai_role_mapped_to_assistant(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        messages = [ChatMessage.ai(text="response")]
        result = fmt._format_messages(messages)
        assert result[0]["role"] == "assistant"

    def test_empty_content_maps_to_none(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        messages = [ChatMessage.ai(text="")]
        result = fmt._format_messages(messages)
        assert result[0]["content"] is None


class TestFormatMessagesWithToolCalls:
    def test_tool_calls_in_ai_message(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        tc = ToolCallBlock(id="c1", name="read", arguments={"path": "/tmp"})
        messages = [ChatMessage.ai(tool_calls=[tc])]
        result = fmt._format_messages(messages)
        assert result[0]["role"] == "assistant"
        assert "tool_calls" in result[0]
        assert result[0]["tool_calls"][0]["function"]["name"] == "read"

    def test_tool_result_message(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        messages = [ChatMessage.tool(tool_call_id="c1", content="file content")]
        result = fmt._format_messages(messages)
        assert result[0]["role"] == "tool"
        assert result[0]["tool_call_id"] == "c1"
        assert result[0]["content"] == "file content"

    def test_tool_result_empty(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        msg = ChatMessage(role="tool", content_blocks=[])
        result = fmt._format_messages(messages=[msg])
        assert result[0]["role"] == "tool"
        assert result[0]["tool_call_id"] == ""


class TestFormatMessagesReasoning:
    def test_reasoning_block_in_ai(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        messages = [ChatMessage.ai(reasoning="think step by step", text="answer")]
        result = fmt._format_messages(messages)
        assert result[0]["reasoning_content"] == "think step by step"
        assert result[0]["content"] == "answer"

    def test_reasoning_block_with_tool_calls(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        tc = ToolCallBlock(id="c1", name="read", arguments={"path": "/tmp"})
        messages = [
            ChatMessage.ai(
                content_blocks=[
                    ReasoningBlock(reasoning="I need to read the file"),
                    TextBlock(text=""),
                    tc,
                ]
            )
        ]
        result = fmt._format_messages(messages)
        assert result[0]["role"] == "assistant"
        assert result[0]["reasoning_content"] == "I need to read the file"
        assert "tool_calls" in result[0]
        assert result[0]["tool_calls"][0]["function"]["name"] == "read"

    def test_reasoning_block_with_image(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        messages = [
            ChatMessage.ai(
                content_blocks=[
                    ReasoningBlock(reasoning="analyzing image"),
                    TextBlock(text="I see the image"),
                    ImageBlock(url="https://example.com/img.png"),
                ]
            )
        ]
        result = fmt._format_messages(messages)
        assert result[0]["reasoning_content"] == "analyzing image"
        content_parts = result[0]["content"]
        assert any(p.get("type") == "image_url" for p in content_parts)


class TestFormatMessagesMultimodal:
    def test_image_url(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        messages = [ChatMessage.user(text_or_blocks=[ImageBlock(url="https://img.png")])]
        result = fmt._format_messages(messages)
        assert result[0]["content"][0]["type"] == "image_url"
        assert result[0]["content"][0]["image_url"]["url"] == "https://img.png"

    def test_image_base64(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        img = ImageBlock(base64="abc", mime_type="image/png")
        messages = [ChatMessage.user(text_or_blocks=[img])]
        result = fmt._format_messages(messages)
        assert result[0]["content"][0]["type"] == "image_url"
        assert "data:image/png;base64,abc" in result[0]["content"][0]["image_url"]["url"]

    def test_audio_block(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        audio = AudioBlock(data="audiodata", mime_type="audio/wav")
        messages = [ChatMessage.user(text_or_blocks=[audio])]
        result = fmt._format_messages(messages)
        assert result[0]["content"][0]["type"] == "input_audio"
        assert result[0]["content"][0]["input_audio"]["format"] == "wav"

    def test_file_block(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        file = FileBlock(base64="filedata", mime_type="application/pdf", filename="doc.pdf")
        messages = [ChatMessage.user(text_or_blocks=[file])]
        result = fmt._format_messages(messages)
        assert result[0]["content"][0]["type"] == "file"
        assert result[0]["content"][0]["file"]["filename"] == "doc.pdf"


class TestFormatTools:
    def test_openai_format_passthrough(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        tools = [{"type": "function", "function": {"name": "read", "parameters": {}}}]
        result = fmt._format_tools(tools)
        assert result == tools

    def test_custom_format_conversion(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        tools = [{"name": "read", "parameters": {"type": "object"}, "description": "Read a file"}]
        result = fmt._format_tools(tools)
        assert result[0]["type"] == "function"
        assert result[0]["function"]["name"] == "read"
        assert result[0]["function"]["description"] == "Read a file"


class TestParseResponse:
    def test_text_only(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        resp = _make_openai_response(content="Hello")
        result = fmt._parse_response(resp)
        assert isinstance(result.content_blocks[0], TextBlock)
        assert result.content_blocks[0].text == "Hello"

    def test_tool_calls(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        tc = _make_tool_call(id="c1", name="read", args='{"path":"/tmp"}')
        resp = _make_openai_response(content=None, tool_calls=[tc])
        result = fmt._parse_response(resp)
        tc_blocks = [b for b in result.content_blocks if isinstance(b, ToolCallBlock)]
        assert len(tc_blocks) == 1
        assert tc_blocks[0].name == "read"
        assert tc_blocks[0].arguments == {"path": "/tmp"}

    def test_tool_calls_invalid_json_args(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        tc = _make_tool_call(args="not json")
        resp = _make_openai_response(content=None, tool_calls=[tc])
        result = fmt._parse_response(resp)
        tc_blocks = [b for b in result.content_blocks if isinstance(b, ToolCallBlock)]
        assert len(tc_blocks) == 1
        assert tc_blocks[0].arguments == {}

    def test_reasoning_content(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        resp = _make_openai_response(content="answer", reasoning_content="thinking...")
        result = fmt._parse_response(resp)
        reasoning = [b for b in result.content_blocks if isinstance(b, ReasoningBlock)]
        assert len(reasoning) == 1
        assert reasoning[0].reasoning == "thinking..."

    def test_no_choices(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        resp = SimpleNamespace(choices=[], model="gpt-4o", usage=None)
        result = fmt._parse_response(resp)
        assert isinstance(result.content_blocks[0], ErrorBlock)

    def test_empty_content_and_no_tool_calls(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        resp = _make_openai_response(content=None, tool_calls=None)
        result = fmt._parse_response(resp)
        assert isinstance(result.content_blocks[-1], TextBlock)
        assert result.content_blocks[-1].text == ""

    def test_token_usage(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150)
        resp = _make_openai_response(usage=usage)
        result = fmt._parse_response(resp)
        assert result.token_usage is not None
        assert result.token_usage.input_tokens == 100
        assert result.token_usage.output_tokens == 50
        assert result.token_usage.total_tokens == 150

    def test_token_usage_cached_tokens(self) -> None:
        """prompt_tokens_details.cached_tokens 归入 cache_read（prompt_tokens 已含 cached）。"""
        fmt = OpenAIFormat(model="gpt-4o")
        usage = SimpleNamespace(
            prompt_tokens=1000,
            completion_tokens=50,
            total_tokens=1050,
            prompt_tokens_details=SimpleNamespace(cached_tokens=768),
        )
        resp = _make_openai_response(usage=usage)
        result = fmt._parse_response(resp)
        assert result.token_usage is not None
        assert result.token_usage.input_tokens == 1000
        assert result.token_usage.cache_read_tokens == 768
        assert result.token_usage.cache_write_tokens == 0

    def test_token_usage_total_fallback_to_input_plus_output(self) -> None:
        """usage 无 total 字段时 total = input + output（与 anthropic 侧对称）。"""
        fmt = OpenAIFormat(model="gpt-4o")
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=50)
        resp = _make_openai_response(usage=usage)
        result = fmt._parse_response(resp)
        assert result.token_usage is not None
        assert result.token_usage.total_tokens == 150

    def test_response_metadata(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        resp = _make_openai_response(model="gpt-4o-mini", finish_reason="length")
        result = fmt._parse_response(resp)
        assert result.response_metadata["model"] == "gpt-4o-mini"
        assert result.response_metadata["finish_reason"] == "length"

    def test_content_as_list_with_text_parts(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        message = SimpleNamespace(
            content=[{"type": "text", "text": "part1"}, {"type": "text", "text": "part2"}],
            tool_calls=None,
        )
        choice = SimpleNamespace(message=message, finish_reason="stop")
        resp = SimpleNamespace(choices=[choice], model="gpt-4o", usage=None)
        result = fmt._parse_response(resp)
        text_blocks = [b for b in result.content_blocks if isinstance(b, TextBlock)]
        assert len(text_blocks) == 2

    def test_content_as_list_with_reasoning(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        message = SimpleNamespace(
            content=[{"type": "reasoning", "text": "think", "reasoning": "think"}],
            tool_calls=None,
        )
        choice = SimpleNamespace(message=message, finish_reason="stop")
        resp = SimpleNamespace(choices=[choice], model="gpt-4o", usage=None)
        result = fmt._parse_response(resp)
        assert any(isinstance(b, ReasoningBlock) for b in result.content_blocks)


class TestConfigureTools:
    def test_configure_tools(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        tools = [{"type": "function", "function": {"name": "read", "parameters": {}}}]
        fmt.configure_tools(tools)
        assert fmt._tools == tools


class TestGenerateIntegration:
    @pytest.mark.asyncio
    async def test_generate_calls_client(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o", api_key="sk-test")

        mock_client = AsyncMock()
        openai_resp = _make_openai_response()
        mock_client.chat = SimpleNamespace()
        mock_client.chat.completions = SimpleNamespace()
        mock_client.chat.completions.create = AsyncMock(return_value=openai_resp)
        fmt._client = mock_client

        messages = [ChatMessage.user(text_or_blocks="hello")]
        result = await fmt.generate(messages)
        assert isinstance(result, LLMResponse)
        assert result.text == "Hello"


class TestVideoBlockProjection:
    def test_video_with_frames_becomes_image_parts(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        video = VideoBlock(
            attachment_id="a" * 64,
            mime_type="video/mp4",
            filename="demo.mp4",
            duration_s=12.5,
            frames=[ImageBlock(base64="frame1", mime_type="image/jpeg")],
        )
        result = fmt._format_messages([ChatMessage.user(text_or_blocks=[video])])
        parts = result[0]["content"]
        assert any(p.get("type") == "image_url" for p in parts)
        assert any(p.get("type") == "text" and "视频附件" in p.get("text", "") for p in parts)

    def test_video_without_frames_becomes_text_placeholder(self) -> None:
        fmt = OpenAIFormat(model="gpt-4o")
        video = VideoBlock(attachment_id="a" * 64, mime_type="video/mp4", filename="demo.mp4")
        result = fmt._format_messages([ChatMessage.user(text_or_blocks=[video])])
        assert isinstance(result[0]["content"], str)
        assert "视频附件" in result[0]["content"]


def _chunk(
    *,
    content: str | None = None,
    reasoning: str | None = None,
    tool: dict[str, Any] | None = None,
    finish_reason: str | None = None,
    usage: Any = None,
    model: str = "gpt-4o",
    choices: bool = True,
) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if tool is not None:
        function: dict[str, Any] = {}
        for key in ("name", "arguments"):
            if tool.get(key) is not None:
                function[key] = tool[key]
        delta["tool_calls"] = [{"index": tool["index"], "id": tool.get("id"), "function": function}]
    body: dict[str, Any] = {"model": model, "choices": []}
    if choices:
        body["choices"] = [{"delta": delta, "finish_reason": finish_reason}]
    if usage is not None:
        body["usage"] = usage
    return body


class _ChunkStream:
    def __init__(self, chunks: list[dict[str, Any]]) -> None:
        self.chunks = chunks
        self.closed = False

    def __aiter__(self) -> Any:
        return self._iter()

    async def _iter(self) -> Any:
        for chunk in self.chunks:
            yield chunk

    async def close(self) -> None:
        self.closed = True


def _visible(response: LLMResponse) -> dict[str, Any]:
    usage = response.token_usage
    return {
        "text": response.text,
        "reasoning": response.reasoning,
        "tools": [(call.id, call.name, call.arguments) for call in response.tool_calls],
        "usage": None
        if usage is None
        else (usage.input_tokens, usage.output_tokens, usage.total_tokens, usage.cache_read_tokens),
        "finish_reason": response.response_metadata.get("finish_reason"),
    }


class _BlockingStream:
    def __init__(self) -> None:
        self.closed = False
        self.started = asyncio.Event()

    def __aiter__(self) -> _BlockingStream:
        return self

    async def __anext__(self) -> dict[str, Any]:
        self.started.set()
        await asyncio.Future()
        raise StopAsyncIteration

    async def close(self) -> None:
        self.closed = True


def _install_completion(fmt: OpenAIFormat, chunks: list[dict[str, Any]]) -> _ChunkStream:
    stream = _ChunkStream(chunks)

    async def create(**kwargs: Any) -> Any:
        fmt._calls.append(kwargs)  # type: ignore[attr-defined]
        if kwargs.get("stream"):
            return stream
        raise AssertionError("non-stream create is not used by this test")

    fmt._calls = []  # type: ignore[attr-defined]
    fmt._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return stream


@pytest.mark.parametrize("adapter", [OpenAIFormat, DeepSeekFormat])
async def test_chat_completions_stream_matches_nonstream_parse(adapter: type[OpenAIFormat]) -> None:
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18)
    full = _make_openai_response(
        content="Hello",
        reasoning_content="think",
        tool_calls=[_make_tool_call(id="c1", name="read", args='{"path":"/tmp"}')],
        usage=usage,
        finish_reason="tool_calls",
    )
    fmt = adapter(model="gpt-4o")
    stream = _install_completion(
        fmt,
        [
            _chunk(content="Hel"),
            _chunk(reasoning="think"),
            _chunk(tool={"index": 0, "id": "c1", "name": "re", "arguments": '{"path":'}),
            _chunk(
                content="lo",
                tool={"index": 0, "name": "ad", "arguments": '"/tmp"}'},
                finish_reason="tool_calls",
            ),
            _chunk(usage=usage, choices=False),
        ],
    )
    fmt.apply_model_overrides(ModelOverrides(extra_params={"stream": True, "vendor_flag": 1}))

    events = [event async for event in fmt.stream([ChatMessage.user(text_or_blocks="hi")])]
    terminal = events[-1].response
    assert terminal is not None
    assert _visible(terminal) == _visible(fmt._parse_response(full))
    assert fmt._calls[-1]["stream"] is True  # type: ignore[attr-defined]
    assert fmt._calls[-1]["stream_options"] == {"include_usage": True}  # type: ignore[attr-defined]
    assert fmt._calls[-1]["vendor_flag"] == 1  # type: ignore[attr-defined]
    assert stream.closed


@pytest.mark.parametrize("adapter", [OpenAIFormat, DeepSeekFormat])
async def test_generate_still_rejects_stream_extra_param(adapter: type[OpenAIFormat]) -> None:
    fmt = adapter(model="gpt-4o")

    async def create(**_kwargs: Any) -> Any:
        raise AssertionError("generate must reject stream before the request")

    fmt._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    fmt.apply_model_overrides(ModelOverrides(extra_params={"stream": True}))
    with pytest.raises(ValueError, match="call stream"):
        await fmt.generate([ChatMessage.user(text_or_blocks="hi")])


async def test_invalid_tool_arguments_match_nonstream_parse() -> None:
    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    full = _make_openai_response(
        content="",
        tool_calls=[_make_tool_call(args="not-json")],
        usage=usage,
        finish_reason="tool_calls",
    )
    fmt = OpenAIFormat(model="gpt-4o")
    _install_completion(
        fmt,
        [
            _chunk(
                tool={"index": 0, "id": "c1", "name": "read", "arguments": "not-json"},
                finish_reason="tool_calls",
            ),
            _chunk(usage=usage, choices=False),
        ],
    )
    events = [event async for event in fmt.stream([])]
    terminal = events[-1].response
    assert terminal is not None
    assert _visible(terminal) == _visible(fmt._parse_response(full))


async def test_chat_completions_stream_closes_on_cancel() -> None:
    fmt = OpenAIFormat(model="gpt-4o")
    blocking = _BlockingStream()

    async def create(**_kwargs: Any) -> _BlockingStream:
        return blocking

    fmt._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    async def consume() -> None:
        async for _event in fmt.stream([ChatMessage.user(text_or_blocks="hi")]):
            pass

    task = asyncio.create_task(consume())
    await blocking.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert blocking.closed
