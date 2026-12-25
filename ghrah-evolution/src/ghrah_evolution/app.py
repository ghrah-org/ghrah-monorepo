# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""独立 Evolution FastAPI 应用。

通过 ``uvicorn ghrah_evolution.app:create_app --factory`` 启动，提供真实的
``/api/v1/evolution`` 接口。当前 v0.3.0 的 Observer 是 aiohttp 宿主，尚未
提供 FastAPI 挂载或同源反向代理，因此该服务需单独运行，不能被伪装为
Kernel provider。

独立进程没有完整 Subject 的 ProjectStore 注入；轨迹目录读取已配置的只读
SQLite 目录，缺失或不可读时接口明确返回错误，任务 worker 仍可独立工作。
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ghrah_evolution.interface import CallerPort
from ghrah_evolution.router import create_router
from ghrah_evolution.service import EvolutionConfig, EvolutionService
from ghrah_evolution.worker import EvolutionWorker

__all__ = ["create_app"]


def create_app(*, caller: CallerPort | None = None) -> FastAPI:
    """构造只含 Evolution 路由的 app。

    宿主在同进程内运行本应用时注入内核 caller，轨迹读取因此经数据属主的
    方案完成；独立进程启动时 caller 为空，轨迹目录接口会明确报错。
    """
    service = EvolutionService(EvolutionConfig.from_env(), caller=caller)
    worker = EvolutionWorker(service)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if os.environ.get("GHRAH_EVOLUTION_WORKER_MODE", "inline") != "external":
            worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app = FastAPI(title="ghrah-evolution", version="0.1.0", lifespan=lifespan)
    configured = os.environ.get("GHRAH_OBSERVER_CORS_ORIGINS", "")
    origins = [origin.strip() for origin in configured.split(",") if origin.strip()] or [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5180",
        "http://127.0.0.1:5180",
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["content-type"],
    )
    app.include_router(create_router(service))
    return app
