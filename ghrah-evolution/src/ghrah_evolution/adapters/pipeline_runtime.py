# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务流水线执行适配器：把现有 ``run_task_end_to_end`` 接到执行器端口。"""

from __future__ import annotations

import threading

from ghrah_evolution.core import (
    ChatFormatCompletion,
    ModelClusterJudge,
    ModelLabelJudge,
    ModelMemberJudge,
    ModelPatchJudge,
    ModelPatchReducer,
    P0Judge,
    run_task_end_to_end,
)
from ghrah_evolution.core.prompts.gateway import GatewayChatFormat
from ghrah_evolution.ports.executor import PipelineOutcome
from ghrah_evolution.ports.model_endpoints import ResolvedModelEndpoint
from ghrah_evolution.service.config import EvolutionConfig

__all__ = ["PipelineRuntime"]


class PipelineRuntime:
    """实现 ``PipelineRunner``：构造网关与各 Judge 后同步跑完整条流水线。"""

    def __init__(self, config: EvolutionConfig) -> None:
        self._config = config

    def run(
        self,
        task_id: str,
        *,
        mode: str,
        target: ResolvedModelEndpoint,
        cancel_event: threading.Event,
    ) -> PipelineOutcome:
        """在调用线程内执行流水线，返回终态摘要。"""
        config = self._config
        chat_format = GatewayChatFormat(
            config.gateway_db or (config.root / "gateway.sqlite3"),
            url=target.url,
            model=target.model,
            api_key=target.api_key,
            api_format=target.api_format,
            api_key_env=config.model_api_key_env,
        )
        completion = ChatFormatCompletion(chat_format)
        result = run_task_end_to_end(
            task_id,
            root=config.root,
            goal_judge=P0Judge(completion, model=chat_format.model),
            member_judge=ModelMemberJudge(completion, model=chat_format.model),
            patch_judge=ModelPatchJudge(completion, model=chat_format.model),
            label_judge=ModelLabelJudge(completion, model=chat_format.model),
            cluster_judge=ModelClusterJudge(completion, model=chat_format.model),
            patch_reducer=ModelPatchReducer(completion, model=chat_format.model),
            should_cancel=cancel_event.is_set,
            install_root=config.install_root,
            auto_adopt=True,
            mode=mode,
        )
        decision = result.get("decision")
        return PipelineOutcome(
            status=str(result.get("status") or ""),
            decision=str(decision) if decision is not None else None,
        )
