# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""把 agentconf 解析出的模型端点转成真实的质检模型客户端。

这里只做字段读取与格式选择，不重新解释端点配置；不支持的 API 格式或缺失字段
会明确失败，而不是悄悄换用别的端点或伪造模型输出。
"""

from __future__ import annotations

import ast
import json
from collections.abc import Mapping
from typing import Any

import httpx
from ghrah.subject.quality.engine.openai import (
    SUPPORTED_FORMATS,
    OpenAIChatClient,
)
from ghrah.subject.quality.engine.openai_wire import secret_text

__all__ = ["create_chat_client", "endpoint_options"]


def endpoint_options(endpoint: Any) -> dict[str, Any]:
    """读取端点 ``connection.connection_options``，兼容映射、JSON 与 Python 字面量。

    ``agentconf`` 生成的 SQLite 配置在秘密值里保存的是 Python 字典字面量（单引号），
    而部分实例可能保存标准 JSON；两种都按原样读成对象，不静默丢弃选项。
    """

    connection = getattr(endpoint, "connection", None)
    raw = getattr(connection, "connection_options", None)
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        return dict(raw)
    text = secret_text(raw).strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError) as exc:
            raise ValueError(f"connection_options 不是合法的选项对象: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("connection_options 必须是映射对象")
    return parsed


def _endpoint_model_name(endpoint: Any) -> str:
    """读取端点解析后的实际模型名。"""

    model = getattr(endpoint, "model", None)
    name = getattr(model, "model_name", None)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("模型端点缺少模型名（model.model_name）")
    return name.strip()


def create_chat_client(
    endpoint: Any,
    *,
    temperature: float | None = None,
    timeout_s: float = 300.0,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> OpenAIChatClient:
    """按已解析的 agentconf 模型端点创建 OpenAI 兼容客户端。

    Args:
        endpoint: ``agentconf`` 的 ``resolve_model_endpoint`` 返回值
        temperature: 采样温度；``None`` 表示不覆盖端点默认值
        timeout_s: 单次模型 HTTP 请求超时（秒）
        http_transport: 测试注入的 httpx transport；生产保持 ``None``

    Raises:
        ValueError: 端点格式不受支持，或缺少 base_url / 模型名
    """

    connection = getattr(endpoint, "connection", None)
    if connection is None:
        raise ValueError("模型端点缺少 connection")
    api_format = str(getattr(connection, "api_format", "") or "")
    if api_format not in SUPPORTED_FORMATS:
        supported = "、".join(sorted(SUPPORTED_FORMATS))
        raise ValueError(
            f"不支持的模型 API 格式 {api_format or '（空）'}；质检适配器当前支持 {supported}"
        )
    base_url = secret_text(getattr(connection, "base_url", None)).strip()
    if not base_url:
        raise ValueError("模型端点缺少 base_url")
    api_key = secret_text(getattr(connection, "api_key", None)).strip() or None
    return OpenAIChatClient(
        base_url=base_url,
        api_key=api_key,
        model=_endpoint_model_name(endpoint),
        api_format=api_format,
        temperature=temperature,
        timeout_s=timeout_s,
        connection_options=endpoint_options(endpoint),
        http_transport=http_transport,
    )
