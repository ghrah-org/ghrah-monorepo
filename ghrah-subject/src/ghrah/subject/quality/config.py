# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查 HTTP 接口层的配置。

任务库根目录与模型端点属于部署环境，不写死在代码里：装配层读一次环境变量，
把结果显式传给 router 与领域服务，测试与本地起服务都不需要改默认值。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = ["QualityHttpConfig"]

_DEFAULT_ROOT = "~/.ghrah/workbench/data/quality"
"""默认任务库根目录；与 workbench 的其它数据目录同级。"""


@dataclass(frozen=True, slots=True)
class QualityHttpConfig:
    """质量检查 HTTP 接口的配置。

    Attributes:
        root: 任务库根目录（``GHRAH_QUALITY_ROOT``）
        model_endpoint: 默认模型端点名（``GHRAH_QUALITY_MODEL_ENDPOINT``）；
            ``None`` 表示交给领域层按 agentconf 解析
        agentconf_db_path: 受信配置库路径（``GHRAH_QUALITY_AGENTCONF_DB``）；
            ``None`` 表示用 agentconf 默认位置
        max_attempts: 同一任务最多被恢复重跑几次（首次执行不算）
    """

    root: Path
    model_endpoint: str | None = None
    agentconf_db_path: str | None = None
    max_attempts: int = 2

    @classmethod
    def from_env(cls) -> QualityHttpConfig:
        """从环境变量读取配置；未设置时用默认值。

        Returns:
            配置对象；``root`` 已展开 ``~`` 并解析为绝对路径
        """

        root = Path(os.environ.get("GHRAH_QUALITY_ROOT", _DEFAULT_ROOT)).expanduser()
        model_endpoint = os.environ.get("GHRAH_QUALITY_MODEL_ENDPOINT") or None
        agentconf_db_path = os.environ.get("GHRAH_QUALITY_AGENTCONF_DB") or None
        return cls(
            root=root.resolve(),
            model_endpoint=model_endpoint,
            agentconf_db_path=agentconf_db_path,
        )
