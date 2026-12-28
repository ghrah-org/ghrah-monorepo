# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 唯一装配根：构造对象图、冻结路由并持有运行时资源。"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah_evolution.adapters.agentconf_models import AgentConfModelEndpointCatalog
from ghrah_evolution.adapters.pipeline_runtime import PipelineRuntime
from ghrah_evolution.adapters.sqlite_tasks import SqliteTaskRepository
from ghrah_evolution.adapters.subject_source import SubjectTrajectorySource
from ghrah_evolution.adapters.subject_trajectory import CallerPort, TrajectoryInterface
from ghrah_evolution.facades import ConfigFacade, TaskFacade, TrajectoryFacade
from ghrah_evolution.ports.executor import PipelineRunner
from ghrah_evolution.ports.model_endpoints import ModelEndpointCatalog
from ghrah_evolution.ports.trajectory_source import TrajectorySource
from ghrah_evolution.routing import Dispatcher, build_routes, validate_contract
from ghrah_evolution.service import (
    ConfigService,
    EvolutionConfig,
    ModelCatalogService,
    TaskExecutor,
    TaskLifecycleService,
    TaskQueryService,
    TrajectoryService,
)

__all__ = ["EvolutionRuntime", "build_runtime"]


@dataclass(slots=True)
class EvolutionRuntime:
    """一次装配得到的运行时对象图；Provider 与 HTTP 共享同一个实例。"""

    config: EvolutionConfig
    repository: SqliteTaskRepository
    executor: TaskExecutor
    query: TaskQueryService
    lifecycle: TaskLifecycleService
    trajectories: TrajectoryService
    models: ModelCatalogService
    dispatcher: Dispatcher

    def start(self) -> None:
        """启动后台执行者。"""
        self.executor.start()

    async def aclose(self) -> None:
        """停止后台执行者并等待在跑作业收尾。"""
        await self.executor.stop()


def build_runtime(
    config: EvolutionConfig,
    *,
    caller: CallerPort | None = None,
    runner: PipelineRunner | None = None,
    model_catalog: ModelEndpointCatalog | None = None,
    trajectory_source: TrajectorySource | None = None,
    interval: float = 1.0,
) -> EvolutionRuntime:
    """按配置构造唯一对象图并校验契约；不启动后台任务。"""
    repository = SqliteTaskRepository(config.root)
    source = trajectory_source
    if source is None:
        source = SubjectTrajectorySource(
            lambda: TrajectoryInterface(caller) if caller is not None else None,
            snapshot_root=config.root,
        )
    trajectories = TrajectoryService(source)
    catalog = model_catalog or AgentConfModelEndpointCatalog(config.agentconf_db)
    models = ModelCatalogService(catalog, config)
    executor = TaskExecutor(
        repository=repository,
        runner=runner or PipelineRuntime(config),
        models=models,
        config=config,
        interval=interval,
    )
    query = TaskQueryService(repository, config, executor)
    lifecycle = TaskLifecycleService(
        repository=repository,
        config=config,
        trajectories=trajectories,
        executor=executor,
        query=query,
    )
    facades = (
        ConfigFacade(ConfigService(config)),
        TrajectoryFacade(trajectories),
        TaskFacade(query, lifecycle),
    )
    routes = build_routes(row for facade in facades for row in facade.routes())
    validate_contract(routes)
    return EvolutionRuntime(
        config=config,
        repository=repository,
        executor=executor,
        query=query,
        lifecycle=lifecycle,
        trajectories=trajectories,
        models=models,
        dispatcher=Dispatcher(routes),
    )
