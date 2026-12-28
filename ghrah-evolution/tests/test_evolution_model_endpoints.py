# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agentconf 端点读取与解析的契约测试。"""

from __future__ import annotations

from pathlib import Path

import pytest
from agentconf import AgentsConfig
from ghrah_evolution.model_endpoints import (
    CHAT_COMPLETIONS,
    RESPONSES,
    EndpointResolutionError,
    list_model_endpoints,
    resolve_model_endpoint,
)
from ghrah_evolution.service import EvolutionConfig, EvolutionService


def _agentconf_db(root: Path) -> Path:
    """造一个只含两条 LLM 端点（聊天/响应各一）的 Agentconf 用户库。"""
    path = root / "agentconf" / "config.db"
    path.parent.mkdir(parents=True)
    with AgentsConfig(path) as client:
        client.create_provider("local", "openai", "https://llm.example/v1", "sk-test")
        client.create_model_endpoint("local", "chat-model", "chat-x", CHAT_COMPLETIONS)
        client.create_model_endpoint("local", "responses-model", "resp-x", RESPONSES)
        client.create_model_endpoint(
            "local", "embedding-model", "emb-x", CHAT_COMPLETIONS, model_type="embedding"
        )
    return path


def test_list_model_endpoints_keeps_llm_chat_and_responses(tmp_path: Path) -> None:
    """目录暴露受支持的 llm 端点，不排除 Responses 或混入嵌入模型。"""
    database = _agentconf_db(tmp_path)
    items = list_model_endpoints(database)
    assert items == [
        {"name": "chat-model", "model_name": "chat-x", "api_format": CHAT_COMPLETIONS},
        {"name": "responses-model", "model_name": "resp-x", "api_format": RESPONSES},
    ]


def test_resolve_model_endpoint_builds_full_url(tmp_path: Path) -> None:
    """解析结果补齐 /chat/completions 并带上密钥。"""
    database = _agentconf_db(tmp_path)
    resolved = resolve_model_endpoint(database, "chat-model")
    assert resolved.url == "https://llm.example/v1/chat/completions"
    assert resolved.model == "chat-x"
    assert resolved.api_key == "sk-test"
    assert resolved.api_format == CHAT_COMPLETIONS


def test_resolve_model_endpoint_maps_responses(tmp_path: Path) -> None:
    """Responses 端点补齐 /responses 并保留接口格式。"""
    database = _agentconf_db(tmp_path)
    resolved = resolve_model_endpoint(database, "responses-model")
    assert (resolved.url, resolved.api_format) == (
        "https://llm.example/v1/responses",
        RESPONSES,
    )
    assert resolve_model_endpoint(database, "responses-model").api_key == "sk-test"


def test_resolve_model_endpoint_reports_unknown_name(tmp_path: Path) -> None:
    """未知端点名给出可读错误而不是 SDK 异常。"""
    database = _agentconf_db(tmp_path)
    with pytest.raises(EndpointResolutionError, match="无法解析"):
        resolve_model_endpoint(database, "missing")


def test_missing_database_is_reported(tmp_path: Path) -> None:
    """库不存在时统一抛端点解析错误。"""
    with pytest.raises(EndpointResolutionError):
        list_model_endpoints(tmp_path / "absent.db")


def test_service_lists_and_resolves_agentconf_endpoints(tmp_path: Path) -> None:
    """服务层直接消费 Agentconf 目录，不再依赖静态模型环境变量。"""
    database = _agentconf_db(tmp_path)
    service = EvolutionService(EvolutionConfig(root=tmp_path / "evolution", agentconf_db=database))
    models = service.list_models()
    assert models == [
        {"name": "chat-model", "model_name": "chat-x", "api_format": CHAT_COMPLETIONS},
        {"name": "responses-model", "model_name": "resp-x", "api_format": RESPONSES},
    ]
    assert service._model_target("chat-model") == (
        "https://llm.example/v1/chat/completions",
        "chat-x",
        "sk-test",
        CHAT_COMPLETIONS,
    )
    assert service._model_target("responses-model") == (
        "https://llm.example/v1/responses",
        "resp-x",
        "sk-test",
        RESPONSES,
    )
