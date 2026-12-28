# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务创建与生命周期用例：创建、开始、重试、取消、采纳、回滚。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from ghrah_evolution.core import rollback_task
from ghrah_evolution.core.domain.errors import TaskStateError
from ghrah_evolution.entity.constants import ACTIVE_STATUSES
from ghrah_evolution.entity.inputs import TasksCreateInput
from ghrah_evolution.entity.results import (
    TaskAdoptVO,
    TaskCancelVO,
    TaskDetailVO,
    TaskJobVO,
    TaskRollbackVO,
)
from ghrah_evolution.entity.values import UNSET
from ghrah_evolution.ports.task_repository import (
    ExecutionRequest,
    SelectedTrajectory,
    TaskRepository,
)
from ghrah_evolution.service.ability import _ability_base, _check_report, load_selected_ability
from ghrah_evolution.service.config import (
    EvolutionConfig,
    ensure_within,
    now_iso,
    safe_task_id,
)
from ghrah_evolution.service.task_executor import TaskExecutor
from ghrah_evolution.service.task_query_service import TaskQueryService
from ghrah_evolution.service.trajectory_service import TrajectoryService

__all__ = ["TaskLifecycleService"]

logger = logging.getLogger(__name__)

_MODES = frozenset({"ingest", "full"})


class TaskLifecycleService:
    """任务写用例；前置条件、幂等判断与状态规则都在这里裁定。"""

    def __init__(
        self,
        *,
        repository: TaskRepository,
        config: EvolutionConfig,
        trajectories: TrajectoryService,
        executor: TaskExecutor,
        query: TaskQueryService,
    ) -> None:
        self._repository = repository
        self._config = config
        self._trajectories = trajectories
        self._executor = executor
        self._query = query

    async def create(self, request: TasksCreateInput) -> TaskDetailVO:
        """创建任务：目录选择（携带 ability）或显式路径二选一。"""
        if request.mode is not None and request.mode not in _MODES:
            raise ValueError("mode 只能是 ingest 或 full")
        if request.selections or request.session_ids:
            if request.ability is None:
                raise ValueError("选择轨迹时必须随请求选择 ability")
            return await self._create_from_catalog(request)
        if request.source_db and request.ability_root:
            return self._create_explicit(request)
        raise ValueError("需要 session_ids + ability，或 source_db + ability_root")

    def _create_explicit(self, request: TasksCreateInput) -> TaskDetailVO:
        if request.source_db is None or request.ability_root is None:
            raise ValueError("需要 source_db + ability_root")
        source = Path(request.source_db).expanduser().resolve()
        package_root = Path(request.ability_root).expanduser().resolve()
        if not source.is_file():
            raise ValueError(f"source_db 不存在: {source}")
        if not package_root.is_dir():
            raise ValueError(f"ability_root 不存在: {package_root}")
        roots = (self._config.projects_root,) if self._config.projects_root else ()
        ensure_within(source, roots, "source_db")
        ability = _ability_base(package_root)
        report = _check_report(package_root, ability)
        resolved_task_id = safe_task_id(request.task_id)
        record = self._repository.create_task(
            task_id=resolved_task_id,
            ability=ability,
            source=source,
            check_report=report,
            created_at=now_iso(),
            session_ids=None,
            selections=None,
        )
        self._repository.save_request(
            resolved_task_id,
            ExecutionRequest(
                source_db=str(source),
                sources=(str(source),),
                ability_root=str(package_root),
                model_endpoint=request.model_endpoint or self._config.default_model,
                session_ids=(),
                selections=(),
                mode=request.mode or self._config.mode,
            ),
        )
        return self._query.get(record.task_id)

    async def _create_from_catalog(self, request: TasksCreateInput) -> TaskDetailVO:
        selection = request.ability
        if selection is None:
            raise ValueError("选择轨迹时必须随请求选择 ability")
        ability, report = load_selected_ability(selection)
        package_root = Path(str(ability.package_root))
        selection_ids = tuple(dict.fromkeys(request.session_ids))
        trajectories = await self._trajectories.resolve(
            selections=request.selections, session_ids=selection_ids
        )
        resolved_task_id = safe_task_id(request.task_id)
        selected = tuple(
            SelectedTrajectory(
                project_id=item.project_id,
                session_id=item.session_id,
                source_db=Path(item.source_db),
            )
            for item in trajectories
        )
        source = trajectories[0].source_db
        session_ids = tuple(item.session_id for item in trajectories)
        record = self._repository.create_task(
            task_id=resolved_task_id,
            ability=ability,
            source=source,
            check_report=report,
            created_at=now_iso(),
            session_ids=session_ids,
            selections=selected,
        )
        sources = tuple(dict.fromkeys(str(item.source_db) for item in selected)) or (str(source),)
        self._repository.save_request(
            resolved_task_id,
            ExecutionRequest(
                source_db=str(source),
                sources=sources,
                ability_root=str(package_root),
                model_endpoint=request.model_endpoint or self._config.default_model,
                session_ids=session_ids,
                selections=selected,
                mode=request.mode or self._config.mode,
            ),
        )
        return self._query.get(record.task_id)

    async def start(self, task_id: str) -> TaskJobVO:
        """入队并认领任务，然后交给执行者调度。"""
        logger.info("[evolution:%s] start requested", task_id)
        if self._executor.is_running(task_id):
            return TaskJobVO(task_id=task_id, job="running")
        task = self._repository.get_task(task_id)
        if task.status == "created":
            if not self._repository.enqueue_task(task_id):
                task = self._repository.get_task(task_id)
        elif task.status != "queued":
            return TaskJobVO(task_id=task_id, job="not_pending", status=task.status)
        if not self._executor.claim_task(task_id):
            status = self._repository.get_task(task_id).status
            if status in ACTIVE_STATUSES:
                return TaskJobVO(task_id=task_id, job="queued", status=status)
            return TaskJobVO(task_id=task_id, job="not_pending", status=status)
        self._executor.schedule(task_id)
        logger.info("[evolution:%s] queued for execution", task_id)
        return TaskJobVO(task_id=task_id, job="queued")

    async def retry(self, task_id: str) -> TaskJobVO:
        """原地重置 failed 任务并重新启动。"""
        logger.info("[evolution:%s] retry requested", task_id)
        if self._executor.is_running(task_id):
            return TaskJobVO(task_id=task_id, job="running")
        task = self._repository.get_task(task_id)
        if task.status != "failed":
            return TaskJobVO(task_id=task_id, job="not_pending", status=task.status)
        if not self._repository.reset_failed_task(task_id):
            return TaskJobVO(task_id=task_id, job="not_pending")
        self._repository.delete_states(task_id)
        logger.info("[evolution:%s] retry reset complete", task_id)
        return await self.start(task_id)

    async def adopt(self, task_id: str) -> TaskAdoptVO:
        """返回评测阶段已记录的安装事实；安装本身由评测阶段自动完成。"""
        task = self._repository.get_task(task_id)
        evaluation = self._repository.get_state(task_id, "evaluation")
        adoption = (
            evaluation.payload.get("adoption") if isinstance(evaluation.payload, dict) else None
        )
        if isinstance(adoption, dict) and adoption:
            return TaskAdoptVO(
                task_id=task_id,
                full_name=adoption.get("full_name", UNSET),
                version=adoption.get("version", UNSET),
                root=adoption.get("root", UNSET),
                package_digest=adoption.get("package_digest", UNSET),
                already_installed=adoption.get("already_installed", UNSET),
            )
        if task.result_version:
            return TaskAdoptVO(
                task_id=task_id,
                version=task.result_version,
                already_installed=True,
            )
        raise TaskStateError("评测阶段未自动安装，任务没有可采纳的候选包")

    async def rollback(self, task_id: str) -> TaskRollbackVO:
        """委托 Core 回退能力；Core 未提供接口时抛任务状态错误。"""
        if self._config.install_root is None:
            raise ValueError("未配置 install_root，无法回退")
        result = await asyncio.to_thread(
            rollback_task,
            task_id,
            root=self._config.root,
            install_root=self._config.install_root,
        )
        removed = result.get("removed", ()) if isinstance(result, dict) else ()
        return TaskRollbackVO(
            task_id=str(result.get("task_id", task_id)) if isinstance(result, dict) else task_id,
            version=str(result.get("version", "")) if isinstance(result, dict) else "",
            removed=tuple(str(item) for item in removed),
        )

    async def cancel(self, task_id: str) -> TaskCancelVO:
        """请求取消正在执行的任务。"""
        if not self._executor.cancel(task_id):
            return TaskCancelVO(task_id=task_id, cancelled=False, reason="not_running")
        return TaskCancelVO(task_id=task_id, cancelled=True)
