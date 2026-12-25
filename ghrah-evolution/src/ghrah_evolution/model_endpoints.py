# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""从 Agentconf 用户库读取演化可用的 LLM 端点。

演化推理只经模型网关的 Chat Completions 传输，因此可选项限定为该接口格式；
连接参数（地址与密钥）只在解析后交给网关，不进入任务事实。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

__all__ = [
    "CHAT_COMPLETIONS",
    "EndpointResolutionError",
    "ResolvedChatEndpoint",
    "list_chat_endpoints",
    "resolve_chat_endpoint",
]

CHAT_COMPLETIONS = "openai.chat_completions"
_SUFFIXES = {CHAT_COMPLETIONS: "/chat/completions"}


class EndpointResolutionError(ValueError):
    """Agentconf 端点不可读取、不受支持或缺少必要连接参数。"""


@dataclass(frozen=True, slots=True)
class ResolvedChatEndpoint:
    """一次演化推理所需的连接参数；密钥不外泄到任务事实。"""

    name: str
    url: str
    model: str
    api_key: str | None


def list_chat_endpoints(database: Path | None) -> list[dict[str, str]]:
    """列出可执行的 Chat Completions 端点；库不可读时抛 ``EndpointResolutionError``。"""
    client = _open(database)
    try:
        rows = client.list_model_endpoints()
    except Exception as exc:  # noqa: BLE001 - SDK 错误类型不公开
        raise EndpointResolutionError("无法读取 Agentconf 模型端点目录") from exc
    finally:
        client.close()
    items = [
        {
            "name": row.name,
            "model_name": row.model_name,
            "api_format": row.api_format,
        }
        for row in rows
        if row.model_type == "llm" and row.api_format == CHAT_COMPLETIONS
    ]
    return sorted(items, key=lambda item: item["name"])


def resolve_chat_endpoint(database: Path | None, name: str) -> ResolvedChatEndpoint:
    """按稳定名称解析端点连接参数，返回可直接提交的完整地址。"""
    selected = name.strip()
    if not selected:
        raise EndpointResolutionError("模型端点名称不能为空")
    client = _open(database)
    try:
        endpoint = client.resolve_model_endpoint(selected)
    except Exception as exc:  # noqa: BLE001 - SDK 错误类型不公开
        raise EndpointResolutionError(f"Agentconf 端点无法解析: {selected}") from exc
    finally:
        client.close()
    if endpoint.model.model_type != "llm":
        raise EndpointResolutionError(f"端点 {selected} 的用途不是 llm")
    connection = endpoint.connection
    if connection.api_format != CHAT_COMPLETIONS:
        raise EndpointResolutionError(
            f"端点 {selected} 的接口格式为 {connection.api_format}，"
            f"演化推理只支持 {CHAT_COMPLETIONS}"
        )
    url = _chat_url(str(connection.base_url.get_secret_value() or ""))
    secret = connection.api_key
    api_key = secret.get_secret_value() if secret is not None else None
    if api_key is not None and not api_key.strip():
        api_key = None
    return ResolvedChatEndpoint(
        name=selected,
        url=url,
        model=endpoint.model.model_name,
        api_key=api_key,
    )


def _chat_url(base: str) -> str:
    suffix = _SUFFIXES[CHAT_COMPLETIONS]
    address = base.strip()
    if not address:
        raise EndpointResolutionError("Agentconf 端点未配置连接地址")
    if address.endswith(suffix):
        trimmed = address
    else:
        trimmed = address.rstrip("/") + suffix
    try:
        parsed = urlsplit(trimmed)
    except ValueError as exc:
        raise EndpointResolutionError("Agentconf 端点地址无效") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise EndpointResolutionError("Agentconf 端点地址无效")
    if parsed.query or parsed.fragment:
        raise EndpointResolutionError("Agentconf 端点地址不能带查询或片段")
    return trimmed


def _open(database: Path | None):
    from agentconf import AgentsConfig

    try:
        return AgentsConfig(database, read_only=True)
    except Exception as exc:  # noqa: BLE001 - SDK 错误类型不公开
        raise EndpointResolutionError("无法打开 Agentconf 用户库") from exc
