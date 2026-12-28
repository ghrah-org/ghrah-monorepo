# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""从 Agentconf 用户库读取演化可用的 LLM 端点。

演化推理支持 Chat Completions 与 Responses；连接参数（地址与密钥）只在解析后
交给网关，不进入任务事实。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

__all__ = [
    "CHAT_COMPLETIONS",
    "RESPONSES",
    "SUPPORTED_FORMATS",
    "EndpointResolutionError",
    "ResolvedModelEndpoint",
    "list_model_endpoints",
    "resolve_model_endpoint",
]

CHAT_COMPLETIONS = "openai.chat_completions"
RESPONSES = "openai.responses"
SUPPORTED_FORMATS = frozenset({CHAT_COMPLETIONS, RESPONSES})
_SUFFIXES = {CHAT_COMPLETIONS: "/chat/completions", RESPONSES: "/responses"}


class EndpointResolutionError(ValueError):
    """Agentconf 端点不可读取、不受支持或缺少必要连接参数。"""


@dataclass(frozen=True, slots=True)
class ResolvedModelEndpoint:
    """一次演化推理所需的连接参数；密钥不外泄到任务事实。"""

    name: str
    url: str
    model: str
    api_key: str | None
    api_format: str


def list_model_endpoints(database: Path | None) -> list[dict[str, str]]:
    """列出可执行的 LLM 端点；库不可读时抛 ``EndpointResolutionError``。"""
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
        if row.model_type == "llm" and row.api_format in SUPPORTED_FORMATS
    ]
    return sorted(items, key=lambda item: item["name"])


def resolve_model_endpoint(database: Path | None, name: str) -> ResolvedModelEndpoint:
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
    api_format = str(connection.api_format)
    if api_format not in SUPPORTED_FORMATS:
        raise EndpointResolutionError(
            f"端点 {selected} 的接口格式为 {api_format}，演化推理不支持该格式"
        )
    url = _endpoint_url(str(connection.base_url.get_secret_value() or ""), api_format)
    secret = connection.api_key
    api_key = secret.get_secret_value() if secret is not None else None
    if api_key is not None and not api_key.strip():
        api_key = None
    return ResolvedModelEndpoint(
        name=selected,
        url=url,
        model=endpoint.model.model_name,
        api_key=api_key,
        api_format=api_format,
    )


def _endpoint_url(base: str, api_format: str) -> str:
    suffix = _SUFFIXES[api_format]
    address = base.strip()
    if not address:
        raise EndpointResolutionError("Agentconf 端点未配置连接地址")
    for known in _SUFFIXES.values():
        if address.endswith(known):
            address = address[: -len(known)].rstrip("/")
            break
    trimmed = address + suffix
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
