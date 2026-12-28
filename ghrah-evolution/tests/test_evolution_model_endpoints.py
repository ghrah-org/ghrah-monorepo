# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""模型端点端口/适配器与目录用例契约测试（Agentconf 直读封装为适配器）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from agentconf import AgentsConfig
from ghrah_evolution.adapters.agentconf_models import AgentConfModelEndpointCatalog
from ghrah_evolution.ports.model_endpoints import (
    CHAT_COMPLETIONS,
    RESPONSES,
    EndpointResolutionError,
    ModelEndpointInfo,
)
from ghrah_evolution.service.config import EvolutionConfig
from ghrah_evolution.service.model_service import ModelCatalogService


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


def test_adapter_lists_llm_chat_and_responses(tmp_path: Path) -> None:
    """目录暴露受支持的 llm 端点，不排除 Responses 或混入嵌入模型。"""
    catalog = AgentConfModelEndpointCatalog(_agentconf_db(tmp_path))
    items = catalog.list()
    assert items == (
        ModelEndpointInfo(name="chat-model", model_name="chat-x", api_format=CHAT_COMPLETIONS),
        ModelEndpointInfo(name="responses-model", model_name="resp-x", api_format=RESPONSES),
    )


def test_adapter_resolves_full_url_and_api_key(tmp_path: Path) -> None:
    """解析结果补齐 /chat/completions 并带上密钥。"""
    catalog = AgentConfModelEndpointCatalog(_agentconf_db(tmp_path))
    resolved = catalog.resolve("chat-model")
    assert resolved.url == "https://llm.example/v1/chat/completions"
    assert resolved.model == "chat-x"
    assert resolved.api_key == "sk-test"
    assert resolved.api_format == CHAT_COMPLETIONS


def test_adapter_maps_responses(tmp_path: Path) -> None:
    """Responses 端点补齐 /responses 并保留接口格式。"""
    catalog = AgentConfModelEndpointCatalog(_agentconf_db(tmp_path))
    resolved = catalog.resolve("responses-model")
    assert (resolved.url, resolved.api_format) == (
        "https://llm.example/v1/responses",
        RESPONSES,
    )
    assert resolved.api_key == "sk-test"


def test_adapter_reports_unknown_name(tmp_path: Path) -> None:
    """未知端点名给出可读错误而不是 SDK 异常。"""
    catalog = AgentConfModelEndpointCatalog(_agentconf_db(tmp_path))
    with pytest.raises(EndpointResolutionError, match="无法解析"):
        catalog.resolve("missing")


def test_missing_database_is_reported(tmp_path: Path) -> None:
    """库不存在时统一抛端点解析错误。"""
    with pytest.raises(EndpointResolutionError):
        AgentConfModelEndpointCatalog(tmp_path / "absent.db").list()


def test_service_lists_and_resolves_through_port(tmp_path: Path) -> None:
    """服务层只依赖目录端口，经适配器读取 Agentconf 目录并保留静态回退。"""
    database = _agentconf_db(tmp_path)
    service = ModelCatalogService(
        AgentConfModelEndpointCatalog(database),
        EvolutionConfig(root=tmp_path / "evolution", agentconf_db=database),
    )
    models = service.list_models()
    assert [(item.name, item.model_name, item.api_format) for item in models] == [
        ("chat-model", "chat-x", CHAT_COMPLETIONS),
        ("responses-model", "resp-x", RESPONSES),
    ]
    assert service.default_endpoint() == "chat-model"
    chat = service.resolve("chat-model")
    assert (chat.url, chat.model, chat.api_key, chat.api_format) == (
        "https://llm.example/v1/chat/completions",
        "chat-x",
        "sk-test",
        CHAT_COMPLETIONS,
    )
    responses = service.resolve("responses-model")
    assert (responses.url, responses.model, responses.api_key, responses.api_format) == (
        "https://llm.example/v1/responses",
        "resp-x",
        "sk-test",
        RESPONSES,
    )


class _EmptyCatalog:
    def list(self) -> tuple[ModelEndpointInfo, ...]:
        return ()

    def resolve(self, name: str):
        raise EndpointResolutionError(f"无法解析模型端点: {name}")


class _StaticCatalog:
    """空目录：让服务层走静态配置回退。"""

    def list(self) -> tuple[ModelEndpointInfo, ...]:
        return ()

    def resolve(self, name: str):
        raise EndpointResolutionError(f"无法解析模型端点: {name}")


def test_service_falls_back_to_static_model_configuration(tmp_path: Path) -> None:
    config = EvolutionConfig(
        root=tmp_path,
        model_chat_completions_url="http://127.0.0.1:9000/v1/chat/completions",
        model_name="deepseek-local",
    )
    service = ModelCatalogService(_StaticCatalog(), config)
    assert [(item.name, item.model_name, item.api_format) for item in service.list_models()] == [
        ("deepseek-local", "deepseek-local", "openai.chat_completions")
    ]
    resolved = service.resolve("deepseek-local")
    assert (resolved.url, resolved.model, resolved.api_key, resolved.api_format) == (
        "http://127.0.0.1:9000/v1/chat/completions",
        "deepseek-local",
        None,
        "openai.chat_completions",
    )
    with pytest.raises(Exception, match="无法解析模型端点"):
        service.resolve("missing")


def test_service_empty_endpoint_is_rejected_by_resolution(tmp_path: Path) -> None:
    from ghrah_evolution.core.domain.errors import EvolutionError

    service = ModelCatalogService(_EmptyCatalog(), EvolutionConfig(root=tmp_path))
    with pytest.raises(EvolutionError, match="未选择模型端点"):
        service.resolve("")
