# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""配置查询用例。"""

from __future__ import annotations

from ghrah_evolution.entity.results import ConfigVO
from ghrah_evolution.service.config import EvolutionConfig

__all__ = ["ConfigService"]


class ConfigService:
    """回答工作台所需的运行配置视图。"""

    def __init__(self, config: EvolutionConfig) -> None:
        self._config = config

    def query(self) -> ConfigVO:
        """返回配置查询 VO。"""
        config = self._config
        return ConfigVO(
            root=str(config.root),
            default_model=config.default_model,
            mode=config.mode,
        )
