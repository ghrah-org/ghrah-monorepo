# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Standalone Evolution FastAPI app（本地联调用）。

生产挂载点在 Observer app 的 ``_create_observer_app``；本模块只给
``uvicorn ghrah.subject.evolution.app:create_app --factory`` 提供独立进程，
便于先联调页面和真实任务，不启动完整 Subject 运行时。

注意：独立进程没有 Subject 的 ProjectStore/Core 端口，轨迹目录接口会返回
``400``；任务 worker 仍可工作。需要真实轨迹目录时使用完整 Subject。
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ghrah.subject.evolution.router import create_router
from ghrah.subject.evolution.service import EvolutionConfig, EvolutionService
from ghrah.subject.evolution.worker import EvolutionWorker

__all__ = ["create_app"]


def create_app() -> FastAPI:
    """构造只含 Evolution 路由的 app。"""
    service = EvolutionService(EvolutionConfig.from_env())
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
