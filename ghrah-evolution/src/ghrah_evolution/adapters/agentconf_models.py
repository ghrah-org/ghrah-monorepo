# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""模型端点目录的 AgentConf 适配器（第一阶段保持现有直读行为）。

演化推理支持 Chat Completions 与 Responses；连接参数（地址与密钥）只在解析后
交给网关，不进入任务事实。待 AgentConf 公开动作可用后，仅替换本适配器实现。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from ghrah_evolution.ports.model_endpoints import (
    CHAT_COMPLETIONS,
    RESPONSES,
    EndpointResolutionError,
    ModelEndpointInfo,
    ResolvedModelEndpoint,
)

__all__ = ["AgentConfModelEndpointCatalog"]

_SUPPORTED_FORMATS = frozenset({CHAT_COMPLETIONS, RESPONSES})
_SUFFIXES = {CHAT_COMPLETIONS: "/chat/completions", RESPONSES: "/responses"}


class AgentConfModelEndpointCatalog:
    """实现 ``ModelEndpointCatalog`` 端口；当前经 AgentConf 只读库读取。"""

    def __init__(self, database: Path | None) -> None:
        self._database = database

    def list(self) -> tuple[ModelEndpointInfo, ...]:
        """列出可执行的 LLM 端点；库不可读时抛 EndpointResolutionError。"""
        client = _open(self._database)
        try:
            rows = client.list_model_endpoints()
        except Exception as exc:  # noqa: BLE001 - SDK 错误类型不公开
            raise EndpointResolutionError("无法读取 Agentconf 模型端点目录") from exc
        finally:
            client.close()
        items = [
            ModelEndpointInfo(
                name=row.name,
                model_name=row.model_name,
                api_format=row.api_format,
            )
            for row in rows
            if row.model_type == "llm" and row.api_format in _SUPPORTED_FORMATS
        ]
        return tuple(sorted(items, key=lambda item: item.name))

    def resolve(self, name: str) -> ResolvedModelEndpoint:
        """按稳定名称解析端点连接参数，返回可直接提交的完整地址。"""
        selected = name.strip()
        if not selected:
            raise EndpointResolutionError("模型端点名称不能为空")
        client = _open(self._database)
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
        if api_format not in _SUPPORTED_FORMATS:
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
