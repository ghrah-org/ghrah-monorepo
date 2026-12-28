# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution FastAPI 应用：Observer 内嵌与独立运行共用同一装配根。

``create_app`` 只负责授权 CORS、生命周期与把 HTTP 适配器挂到运行时上；
业务动作全部进入运行时共享的 Dispatcher。
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ghrah_evolution.adapters.subject_trajectory import CallerPort
from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.service.config import EvolutionConfig
from ghrah_evolution.transport.http import create_router

__all__ = ["create_app"]


def create_app(
    *, caller: CallerPort | None = None, config: EvolutionConfig | None = None
) -> FastAPI:
    """构造只含 Evolution 路由的 app。

    宿主在同进程内运行本应用时注入内核 caller，轨迹读取因此经数据属主的
    公开动作完成；独立进程启动时 caller 为空，轨迹目录接口会明确报错。
    """
    resolved = config or EvolutionConfig.from_env()
    runtime = build_runtime(resolved, caller=caller)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if os.environ.get("GHRAH_EVOLUTION_WORKER_MODE", "inline") != "external":
            runtime.start()
        try:
            yield
        finally:
            await runtime.aclose()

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
    app.include_router(create_router(runtime))
    return app
