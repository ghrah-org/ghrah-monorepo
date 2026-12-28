# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""模型端点目录用例：目录查询、默认端点与执行期解析。"""

from __future__ import annotations

import logging

from ghrah_evolution.core.domain.errors import EvolutionError
from ghrah_evolution.entity.results import ModelEndpointVO
from ghrah_evolution.ports.model_endpoints import (
    EndpointResolutionError,
    ModelEndpointCatalog,
    ResolvedModelEndpoint,
)
from ghrah_evolution.service.config import EvolutionConfig

__all__ = ["ModelCatalogService"]

logger = logging.getLogger(__name__)


class ModelCatalogService:
    """经注入的目录端口列出与解析模型端点；保留静态配置回退行为。"""

    def __init__(self, catalog: ModelEndpointCatalog, config: EvolutionConfig) -> None:
        self._catalog = catalog
        self._config = config

    def list_models(self) -> tuple[ModelEndpointVO, ...]:
        """返回可执行端点；目录不可读时记日志并退回静态配置。"""
        try:
            items = self._catalog.list()
        except EndpointResolutionError:
            logger.exception("读取 Agentconf 端点目录失败，退回静态模型配置")
            items = ()
        if items:
            return tuple(
                ModelEndpointVO(
                    name=item.name,
                    model_name=item.model_name,
                    api_format=item.api_format,
                )
                for item in items
            )
        config = self._config
        if not config.model_chat_completions_url or not config.model_name:
            return ()
        return (
            ModelEndpointVO(
                name=config.model_name,
                model_name=config.model_name,
                api_format="openai.chat_completions",
            ),
        )

    def default_endpoint(self) -> str:
        """未显式选择端点时取目录中第一个端点或静态模型名。"""
        items = self.list_models()
        if items:
            return items[0].name
        return str(self._config.model_name or "")

    def resolve(self, endpoint: str) -> ResolvedModelEndpoint:
        """把任务所选端点名解析为完整连接参数；静态配置可作同名额回落。"""
        if not endpoint:
            raise EvolutionError("未选择模型端点，无法执行演化推理")
        try:
            return self._catalog.resolve(endpoint)
        except EndpointResolutionError as exc:
            config = self._config
            static = config.model_chat_completions_url
            if static and config.model_name == endpoint:
                return ResolvedModelEndpoint(
                    name=endpoint,
                    url=static,
                    model=endpoint,
                    api_key=None,
                    api_format="openai.chat_completions",
                )
            raise EvolutionError(str(exc)) from exc
