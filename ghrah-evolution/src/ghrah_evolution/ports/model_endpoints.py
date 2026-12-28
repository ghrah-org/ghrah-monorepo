# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""模型端点目录端口：演化推理只经此接口发现与解析 LLM 端点。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

__all__ = [
    "CHAT_COMPLETIONS",
    "RESPONSES",
    "EndpointResolutionError",
    "ModelEndpointCatalog",
    "ModelEndpointInfo",
    "ResolvedModelEndpoint",
]

CHAT_COMPLETIONS = "openai.chat_completions"
RESPONSES = "openai.responses"


class EndpointResolutionError(ValueError):
    """模型端点目录不可读、名称未知、不受支持或缺少连接参数。"""


@dataclass(frozen=True, slots=True)
class ModelEndpointInfo:
    """目录中的一个可执行 LLM 端点。"""

    name: str
    model_name: str
    api_format: str


@dataclass(frozen=True, slots=True)
class ResolvedModelEndpoint:
    """一次推理所需的完整连接参数；密钥只交给网关，不进入任务事实。"""

    name: str
    url: str
    model: str
    api_key: str | None
    api_format: str


class ModelEndpointCatalog(Protocol):
    """模型端点目录端口。"""

    def list(self) -> tuple[ModelEndpointInfo, ...]:
        """列出受支持的 LLM 端点。"""

    def resolve(self, name: str) -> ResolvedModelEndpoint:
        """解析指定名称端点的连接参数。"""
