# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查服务的预算与引擎装配 mixin（本模块只负责构造，不做判定）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ghrah.subject.quality.engine.agent import AgentCheckEngine
from ghrah.subject.quality.engine.base import CheckEngine
from ghrah.subject.quality.engine.bridge import create_chat_client
from ghrah.subject.quality.engine.prompt import PROMPT_VERSION
from ghrah.subject.quality.engine.tools import PackageToolbox
from ghrah.subject.quality.errors import QualityUnavailableError
from ghrah.subject.quality.models import Budget, CheckTask
from ghrah.subject.quality.store import CheckStore

__all__ = ["_EngineFactoryMixin"]


class _EngineFactoryMixin:
    """构造引擎：测试可注入工厂，生产按端点创建真实 agent 引擎。"""

    def _budget(self) -> Budget:
        """按配置生成默认预算。"""

        return Budget(
            max_turns=self._settings.max_turns,
            max_tool_calls=self._settings.max_tool_calls,
            timeout_s=self._settings.timeout_s,
        )

    def _make_engine(self, task: CheckTask, store: CheckStore) -> CheckEngine:
        """构造引擎：注入优先，否则按端点创建 agent 引擎。"""

        if self._engine_factory is not None:
            return self._engine_factory(task, store)
        endpoint = self._resolve_endpoint(task)
        llm = self._create_llm(endpoint)
        toolbox = PackageToolbox(Path(task.ability.path))
        trajectory = None
        if self._settings.persist_trajectory:
            trajectory = lambda record: store.append_trajectory(task.check_id, record)  # noqa: E731
        return AgentCheckEngine(
            llm=llm,
            toolbox=toolbox,
            body_limit=self._settings.body_limit,
            trajectory=trajectory,
            prompt_version=PROMPT_VERSION,
        )

    def _create_llm(self, endpoint: str) -> Any:
        """按端点名创建模型适配器；任何失败都归为"环境不可用"。"""

        try:
            from agentconf import AgentsConfig

            with AgentsConfig(self._settings.agentconf_db_path, read_only=True) as client:
                resolved = client.resolve_model_endpoint(endpoint)
        except Exception as exc:  # noqa: BLE001 - agentconf 的异常类型不属于本模块
            raise QualityUnavailableError(f"模型端点不可用: {endpoint} ({exc})") from exc

        try:
            return create_chat_client(
                resolved,
                temperature=self._settings.temperature,
                timeout_s=float(self._settings.timeout_s),
            )
        except Exception as exc:  # noqa: BLE001
            raise QualityUnavailableError(f"模型适配器创建失败: {endpoint} ({exc})") from exc
