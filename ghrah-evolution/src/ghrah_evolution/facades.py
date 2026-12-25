# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""动作处理函数：只做参数整形，业务仍在 :class:`EvolutionService`。"""

from __future__ import annotations

from typing import Any

from ghrah_evolution.actions import Action
from ghrah_evolution.inputs import (
    CatalogTrajectoriesInput,
    EmptyInput,
    TaskIdInput,
    TasksCreateInput,
    TasksListInput,
)
from ghrah_evolution.routing import RouteSpec
from ghrah_evolution.service import EvolutionService

__all__ = ["HANDLERS"]

_MODES = frozenset({"ingest", "full"})


def _config(service: EvolutionService, _payload: EmptyInput) -> dict[str, Any]:
    config = service.config
    return {"root": str(config.root), "default_model": config.default_model, "mode": config.mode}


def _catalog_trajectories(service: EvolutionService, payload: CatalogTrajectoriesInput) -> Any:
    return service.list_trajectories(
        limit=payload.limit, offset=payload.offset, interface_url=payload.interface_url
    )


def _catalog_abilities(service: EvolutionService, _payload: EmptyInput) -> Any:
    return service.list_abilities()


def _models_list(service: EvolutionService, _payload: EmptyInput) -> Any:
    return service.list_models()


def _tasks_list(service: EvolutionService, payload: TasksListInput) -> Any:
    if payload.view == "full":
        return service.list_tasks()
    return service.list_task_summaries(
        limit=payload.limit, cursor=payload.cursor, status=payload.status
    )


def _tasks_create(service: EvolutionService, payload: TasksCreateInput) -> Any:
    if payload.mode is not None and payload.mode not in _MODES:
        raise ValueError("mode 只能是 ingest 或 full")
    if payload.selections or payload.session_ids:
        if not payload.ability_full_name:
            raise ValueError("选择轨迹时必须选择 ability")
        selections = [
            {"project_id": item.project_id, "session_id": item.session_id}
            for item in payload.selections
        ]
        return service.create_from_catalog(
            session_ids=list(payload.session_ids),
            selections=selections,
            ability_full_name=payload.ability_full_name,
            model_endpoint=payload.model_endpoint,
            task_id=payload.task_id,
            mode=payload.mode,
            interface_url=payload.interface_url,
        )
    if payload.source_db and payload.ability_root:
        return service.create(
            source_db=payload.source_db,
            ability_root=payload.ability_root,
            model_endpoint=payload.model_endpoint,
            task_id=payload.task_id,
            mode=payload.mode,
        )
    raise ValueError("需要 session_ids + ability_full_name，或 source_db + ability_root")


def _task_get(service: EvolutionService, payload: TaskIdInput) -> Any:
    return service.get(payload.task_id)


def _task_view_get(service: EvolutionService, payload: TaskIdInput) -> Any:
    return service.get_view(payload.task_id)


def _task_start(service: EvolutionService, payload: TaskIdInput) -> Any:
    return service.start(payload.task_id)


def _task_retry(service: EvolutionService, payload: TaskIdInput) -> Any:
    return service.retry(payload.task_id)


def _task_adopt(service: EvolutionService, payload: TaskIdInput) -> Any:
    return service.adopt(payload.task_id)


def _task_rollback(service: EvolutionService, payload: TaskIdInput) -> Any:
    return service.rollback(payload.task_id)


def _task_cancel(service: EvolutionService, payload: TaskIdInput) -> Any:
    return service.cancel(payload.task_id)


HANDLERS: tuple[RouteSpec, ...] = (
    RouteSpec(Action.CONFIG_GET, EmptyInput, _config, "NO_EFFECT"),
    RouteSpec(
        Action.CATALOG_TRAJECTORIES, CatalogTrajectoriesInput, _catalog_trajectories, "NO_EFFECT"
    ),
    RouteSpec(Action.CATALOG_ABILITIES, EmptyInput, _catalog_abilities, "NO_EFFECT"),
    RouteSpec(Action.MODELS_LIST, EmptyInput, _models_list, "NO_EFFECT"),
    RouteSpec(Action.TASKS_LIST, TasksListInput, _tasks_list, "NO_EFFECT"),
    RouteSpec(Action.TASKS_CREATE, TasksCreateInput, _tasks_create, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_GET, TaskIdInput, _task_get, "NO_EFFECT"),
    RouteSpec(Action.TASK_VIEW_GET, TaskIdInput, _task_view_get, "NO_EFFECT"),
    RouteSpec(Action.TASK_START, TaskIdInput, _task_start, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_RETRY, TaskIdInput, _task_retry, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_ADOPT, TaskIdInput, _task_adopt, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_ROLLBACK, TaskIdInput, _task_rollback, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_CANCEL, TaskIdInput, _task_cancel, "EFFECT_OCCURRED"),
)
