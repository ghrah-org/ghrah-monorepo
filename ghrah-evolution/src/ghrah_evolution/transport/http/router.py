# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution HTTP 传输适配器：Pydantic 形状校验 → Dispatcher → wire 响应。

路由函数不写 SQL、不承载业务规则；业务结果与 Provider 走同一个分派器。
"""

from __future__ import annotations

import asyncio
import gzip
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict

from ghrah_evolution.bootstrap import EvolutionRuntime, build_runtime
from ghrah_evolution.core import EvolutionError, TaskNotFoundError
from ghrah_evolution.routing import Action, CallContext, encode_outcome
from ghrah_evolution.service.config import EvolutionConfig

__all__ = ["create_router"]


class TrajectorySelectionBody(BaseModel):
    """跨 project 轨迹选择；project_id 用于消歧，不参与轨迹内容。"""

    project_id: str
    session_id: str


class AbilitySelectionBody(BaseModel):
    """所选 ability 版本的完整描述：来自 Core 能力目录，后端只核验不查找。"""

    model_config = ConfigDict(extra="forbid")

    full_name: str
    version: str
    package_root: str
    package_digest: str
    files: dict[str, str]


class CreateTaskBody(BaseModel):
    """创建任务请求体；业务前置条件由生命周期用例裁定。"""

    source_db: str | None = None
    ability_root: str | None = None
    session_ids: list[str] = []
    selections: list[TrajectorySelectionBody] = []
    ability: AbilitySelectionBody | None = None
    model_endpoint: str | None = None
    task_id: str | None = None
    mode: str | None = None


def create_router(runtime: EvolutionRuntime | None = None) -> APIRouter:
    """构造 HTTP 路由；未知配置时经唯一装配根构造运行时。"""
    resolved = runtime or build_runtime(EvolutionConfig.from_env())

    async def require_token(request: Request) -> None:
        token = resolved.config.api_token
        if token and request.headers.get("x-evolution-token") != token:
            raise HTTPException(status_code=401, detail="缺少或错误的 evolution token")

    async def execute(action: Action, arguments: dict[str, Any]) -> tuple[Any, str]:
        try:
            outcome = await resolved.dispatcher.dispatch(
                action, CallContext(channel="http"), arguments
            )
            return encode_outcome(action, outcome)
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, EvolutionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    router = APIRouter(
        prefix="/api/v1/evolution",
        tags=["evolution"],
        dependencies=[Depends(require_token)],
    )

    @router.get("/config")
    async def config() -> Any:
        value, _effect = await execute(Action.CONFIG_GET, {})
        return value

    @router.get("/catalog/trajectories")
    async def list_trajectories(limit: int = 200, offset: int = 0) -> Any:
        value, _effect = await execute(
            Action.CATALOG_TRAJECTORIES, {"limit": limit, "offset": offset}
        )
        return value

    @router.get("/tasks")
    async def list_tasks(
        limit: int = 50,
        cursor: str | None = None,
        status_filter: str | None = Query(None, alias="status"),
        view: str = "summary",
    ) -> Any:
        value, _effect = await execute(
            Action.TASKS_LIST,
            {"limit": limit, "cursor": cursor, "status": status_filter, "view": view},
        )
        return value

    @router.post("/tasks", status_code=status.HTTP_201_CREATED)
    async def create_task(body: CreateTaskBody) -> Any:
        payload = body.model_dump()
        value, _effect = await execute(Action.TASKS_CREATE, payload)
        return value

    @router.get("/tasks/{task_id}")
    async def get_task(task_id: str) -> Any:
        value, _effect = await execute(Action.TASK_GET, {"task_id": task_id})
        return value

    @router.get("/tasks/{task_id}/view")
    async def get_task_view(task_id: str, request: Request) -> Response:
        payload, _effect = await execute(Action.TASK_VIEW_GET, {"task_id": task_id})
        etag = str(payload.get("etag") or "")
        headers = {
            "ETag": etag,
            "Cache-Control": "private, no-cache",
            "Vary": "Accept-Encoding",
        }
        if etag and _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) >= 1024 and "gzip" in request.headers.get("accept-encoding", ""):
            body = gzip.compress(body, compresslevel=6)
            headers["Content-Encoding"] = "gzip"
        return Response(content=body, media_type="application/json", headers=headers)

    @router.post("/tasks/{task_id}/start", status_code=status.HTTP_202_ACCEPTED)
    @router.post("/tasks/{task_id}/run", status_code=status.HTTP_202_ACCEPTED)
    async def start_task(task_id: str) -> Any:
        value, _effect = await execute(Action.TASK_START, {"task_id": task_id})
        return value

    @router.post("/tasks/{task_id}/retry", status_code=status.HTTP_202_ACCEPTED)
    async def retry_task(task_id: str) -> Any:
        value, _effect = await execute(Action.TASK_RETRY, {"task_id": task_id})
        return value

    @router.post("/tasks/{task_id}/adopt", status_code=status.HTTP_202_ACCEPTED)
    async def adopt_task(task_id: str) -> Any:
        value, _effect = await execute(Action.TASK_ADOPT, {"task_id": task_id})
        return value

    @router.post("/tasks/{task_id}/rollback", status_code=status.HTTP_202_ACCEPTED)
    async def rollback_task(task_id: str) -> Any:
        value, _effect = await execute(Action.TASK_ROLLBACK, {"task_id": task_id})
        return value

    @router.post("/tasks/{task_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
    async def cancel_task(task_id: str) -> Any:
        value, _effect = await execute(Action.TASK_CANCEL, {"task_id": task_id})
        return value

    @router.get("/tasks/{task_id}/events")
    async def task_events(task_id: str) -> StreamingResponse:
        await execute(Action.TASK_GET, {"task_id": task_id})

        async def generate() -> Any:
            while True:
                try:
                    task, _effect = await execute(Action.TASK_GET, {"task_id": task_id})
                except HTTPException as exc:
                    if exc.status_code == 404:
                        yield 'event: error\ndata: {"message": "task not found"}\n\n'
                    else:
                        detail = json.dumps({"message": exc.detail}, ensure_ascii=False)
                        yield f"event: error\ndata: {detail}\n\n"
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
    async def download_artifact(task_id: str, artifact_path: str) -> Any:
        raise HTTPException(
            status_code=404,
            detail=f"任务产物已改为数据库状态，不再提供文件下载: {task_id}/{artifact_path}",
        )

    return router


def _etag_matches(header: str | None, etag: str) -> bool:
    """支持 If-None-Match 的弱比较与列表形式。"""
    if not header:
        return False
    for token in header.split(","):
        candidate = token.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == etag:
            return True
    return False
