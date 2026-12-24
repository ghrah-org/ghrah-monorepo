# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""真实 agentconf 配置库到 OpenAI 兼容客户端的边界测试。

用 ``agentconf`` 在临时目录建一个真实 SQLite 配置库，验证只读端点发现、端点解析与
请求线格式；HTTP 层用 ``httpx.MockTransport`` 截获，不发真实网络请求。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from agentconf import AgentsConfig
from ghrah.subject.quality.engine.bridge import create_chat_client
from ghrah.subject.quality.engine.chat import ChatMessage
from ghrah.subject.quality.service_config import discover_tool_capable_endpoints


def _seed_agentconf(db_path: Path) -> None:
    """建一个含单个 OpenAI Chat Completions 端点与连接选项的配置库。"""

    with AgentsConfig(db_path) as config:
        config.create_provider(
            "quality-upstream",
            "openai",
            "https://llm.example/v1",
            "sk-agentconf",
            connection_options={"headers": {"X-Tenant": "quality"}},
        )
        config.create_model_endpoint(
            "quality-upstream",
            "primary",
            "gpt-quality-test",
            "openai.chat_completions",
        )


async def test_real_agentconf_discovery_resolves_and_sends_openai_chat_request(
    tmp_path: Path,
) -> None:
    """从真实 agentconf 库发现唯一端点，桥接成 httpx 客户端并按 Chat 协议发请求。"""

    db_path = tmp_path / "agentconf.sqlite"
    _seed_agentconf(db_path)

    assert discover_tool_capable_endpoints(str(db_path)) == ["primary"]

    seen: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                str(request.url),
                dict(request.headers),
                json.loads(request.content.decode("utf-8")),
            )
        )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
            },
        )

    with AgentsConfig(db_path, read_only=True) as config:
        resolved = config.resolve_model_endpoint("primary")

    client = create_chat_client(
        resolved,
        temperature=0.2,
        timeout_s=5.0,
        http_transport=httpx.MockTransport(handler),
    )
    assert client.model == "gpt-quality-test"
    assert client.api_format == "openai.chat_completions"

    response = await client.generate(
        [ChatMessage.system("system prompt"), ChatMessage.user("hello")],
        tools=[
            {
                "name": "read_file",
                "description": "读取包内文件",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            }
        ],
    )

    assert response.text == "ok"
    assert response.usage is not None
    assert (response.usage.input_tokens, response.usage.output_tokens) == (7, 3)
    assert response.response_metadata == {"finish_reason": "stop"}
    assert len(seen) == 1
    url, headers, payload = seen[0]
    assert url == "https://llm.example/v1/chat/completions"
    assert headers["authorization"] == "Bearer sk-agentconf"
    assert headers["x-tenant"] == "quality"
    assert payload["model"] == "gpt-quality-test"
    assert payload["temperature"] == 0.2
    assert payload["stream"] is False
    assert payload["tool_choice"] == "auto"
    assert payload["tools"][0]["type"] == "function"
    assert payload["tools"][0]["function"]["name"] == "read_file"
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]
    assert payload["messages"][0]["content"] == "system prompt"


def test_bridge_rejects_unsupported_api_format_without_fallback(tmp_path: Path) -> None:
    """不支持的 API 格式明确失败，不会悄悄换成 Chat Completions。"""

    db_path = tmp_path / "agentconf.sqlite"
    with AgentsConfig(db_path) as config:
        config.create_provider("quality-upstream", "openai", "https://llm.example/v1", "sk-test")
        config.create_model_endpoint(
            "quality-upstream", "custom", "gpt-custom", "vendor.custom-wire"
        )

    with AgentsConfig(db_path, read_only=True) as config:
        resolved = config.resolve_model_endpoint("custom")

    try:
        create_chat_client(resolved)
    except ValueError as exc:
        assert "不支持的模型 API 格式" in str(exc)
        assert "vendor.custom-wire" in str(exc)
    else:  # pragma: no cover - 明确失败路径
        raise AssertionError("不支持的 api_format 应该抛出 ValueError")
