# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution REST 路由。

挂在 Observer FastAPI app 上，路径统一在 ``/api/v1/evolution`` 下；任务执行走
后台线程，创建和查询都是短请求。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from ghrah.subject.evolution.core import EvolutionError, TaskNotFoundError
from ghrah.subject.evolution.service import EvolutionConfig, EvolutionService

__all__ = ["create_router"]


class TrajectorySelection(BaseModel):
    """跨 project 轨迹选择；project_id 用于消歧，不参与轨迹内容。"""

    project_id: str
    session_id: str


class CreateTaskBody(BaseModel):
    """创建任务请求；二选一：目录选择或显式路径。"""

    source_db: str | None = None
    ability_root: str | None = None
    session_ids: list[str] = []
    selections: list[TrajectorySelection] = []
    ability_full_name: str | None = None
    model_endpoint: str | None = None
    task_id: str | None = None
    mode: str | None = None


def create_router(
    service: EvolutionService | None = None,
) -> APIRouter:
    """构造路由；测试可注入 service。"""
    resolved = service or EvolutionService(EvolutionConfig.from_env())

    async def require_token(request: Request) -> None:
        token = resolved.config.api_token
        if token and request.headers.get("x-evolution-token") != token:
            raise HTTPException(status_code=401, detail="缺少或错误的 evolution token")

    router = APIRouter(
        prefix="/api/v1/evolution",
        tags=["evolution"],
        dependencies=[Depends(require_token)],
    )

    @router.get("/config")
    async def config() -> dict[str, Any]:
        return {
            "root": str(resolved.config.root),
            "default_model": resolved.config.default_model,
            "mode": "ingest",
        }

    @router.get("/catalog/trajectories")
    async def list_trajectories(limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
        return await _call(resolved.list_trajectories, limit=limit, offset=offset)

    @router.get("/catalog/abilities")
    async def list_abilities() -> list[dict[str, Any]]:
        return await _call(resolved.list_abilities)

    @router.get("/models")
    async def list_models() -> list[dict[str, Any]]:
        return await _call(resolved.list_models)

    @router.get("/tasks")
    async def list_tasks() -> list[dict[str, Any]]:
        return await _call(resolved.list_tasks)

    @router.post("/tasks", status_code=status.HTTP_201_CREATED)
    async def create_task(body: CreateTaskBody) -> dict[str, Any]:
        if body.mode is not None and body.mode not in {"ingest", "full"}:
            raise HTTPException(status_code=400, detail="mode 只能是 ingest 或 full")
        if body.selections or body.session_ids:
            if not body.ability_full_name:
                raise HTTPException(status_code=400, detail="选择轨迹时必须选择 ability")
            return await _call(
                resolved.create_from_catalog,
                session_ids=body.session_ids,
                selections=[item.model_dump() for item in body.selections],
                ability_full_name=body.ability_full_name,
                model_endpoint=body.model_endpoint,
                task_id=body.task_id,
                mode=body.mode,
            )
        if body.source_db and body.ability_root:
            return await _call(
                resolved.create,
                source_db=body.source_db,
                ability_root=body.ability_root,
                model_endpoint=body.model_endpoint,
                task_id=body.task_id,
                mode=body.mode,
            )
        raise HTTPException(
            status_code=400,
            detail="需要 session_ids + ability_full_name，或 source_db + ability_root",
        )

    @router.get("/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        return await _call(resolved.get, task_id)

    @router.post("/tasks/{task_id}/start", status_code=status.HTTP_202_ACCEPTED)
    @router.post("/tasks/{task_id}/run", status_code=status.HTTP_202_ACCEPTED)
    async def start_task(task_id: str) -> dict[str, Any]:
        return await _call(resolved.start, task_id)

    @router.post("/tasks/{task_id}/retry", status_code=status.HTTP_202_ACCEPTED)
    async def retry_task(task_id: str) -> dict[str, Any]:
        return await _call(resolved.retry, task_id)

    @router.post("/tasks/{task_id}/adopt", status_code=status.HTTP_202_ACCEPTED)
    async def adopt_task(task_id: str) -> dict[str, Any]:
        return await _call(resolved.adopt, task_id)

    @router.post("/tasks/{task_id}/rollback", status_code=status.HTTP_202_ACCEPTED)
    async def rollback_task(task_id: str) -> dict[str, Any]:
        return await _call(resolved.rollback, task_id)

    @router.post("/tasks/{task_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
    async def cancel_task(task_id: str) -> dict[str, Any]:
        return await _call(resolved.cancel, task_id)

    @router.get("/tasks/{task_id}/events")
    async def task_events(task_id: str) -> StreamingResponse:
        try:
            resolved.get(task_id)
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        async def generate() -> Any:
            while True:
                try:
                    task = resolved.get(task_id)
                except TaskNotFoundError, ValueError:
                    yield 'event: error\ndata: {"message": "task not found"}\n\n'
                    return
                yield f"data: {json.dumps(task, ensure_ascii=False)}\n\n"
                if task.get("status") in {"done", "rejected", "failed"} or task.get("run_result"):
                    return
                await asyncio.sleep(2)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/tasks/{task_id}/artifacts/{artifact_path:path}")
    async def download_artifact(task_id: str, artifact_path: str) -> FileResponse:
        try:
            path = resolved.artifact_path(task_id, artifact_path)
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(path, filename=path.name)

    return router


async def _call(function: Any, *args: Any, **kwargs: Any) -> Any:
    """把领域异常映射成 HTTP 语义。"""
    try:
        result = function(*args, **kwargs)
        return await result if hasattr(result, "__await__") else result
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, EvolutionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
