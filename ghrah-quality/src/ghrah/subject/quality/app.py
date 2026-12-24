# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查的独立 FastAPI 应用工厂。

原实现把 :func:`ghrah.subject.quality.router.create_router` 挂在 Observer 进程里；
独立部署时由本模块提供真实的 ASGI 应用：装配路由、可选的 CORS 中间件，并在
lifespan 收尾阶段调用 :meth:`QualityCheckService.aclose` 取消在跑任务、关闭任务库。

独立运行时没有 Observer 的 Project 存储，``project_store`` 默认为 ``None``，因此
创建任务时不校验 ``project_id`` 是否存在（与原路由未装配 project_store 时的行为
一致）。需要校验 Project 归属的宿主仍应直接挂载 :func:`create_router` 并传入
``project_store``。
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.router import create_router
from ghrah.subject.quality.service import QualityCheckService, QualityCheckSettings

__all__ = ["create_app"]

_CORS_ENV = "GHRAH_QUALITY_CORS_ORIGINS"
"""逗号分隔的跨域来源白名单；未设置时不启用 CORS 中间件。"""


def _cors_origins() -> tuple[str, ...]:
    """从环境变量读取 CORS 白名单（去空白、去空项）。"""

    raw = os.environ.get(_CORS_ENV, "")
    return tuple(origin.strip() for origin in raw.split(",") if origin.strip())


def create_app(
    service: QualityCheckService | None = None,
    *,
    config: QualityHttpConfig | None = None,
    project_store: Any | None = None,
    ability_roots: tuple[Path, ...] = (),
    cors_origins: tuple[str, ...] | None = None,
) -> FastAPI:
    """构造可独立启动的质量检查 ASGI 应用。

    路由仍挂在 ``/api/v1/quality`` 下，请求/响应模型、状态码与错误体完全来自原
    :func:`create_router`。``service`` 的生命周期归应用所有：lifespan 退出时无论
    是注入的还是默认构造的实例都会调用 ``aclose``。

    Args:
        service: 质量检查服务；``None`` 时按 ``config`` 构造默认服务
        config: HTTP 层配置；``None`` 时读环境变量（``GHRAH_QUALITY_ROOT`` 等）
        project_store: Project 存储端口；独立运行时保持 ``None`` 不校验归属
        ability_roots: 解析 ``ability`` 身份用的用户安装根
        cors_origins: 允许跨域的来源；``None`` 时读 ``GHRAH_QUALITY_CORS_ORIGINS``

    Returns:
        FastAPI 应用；运行中的服务实例挂在 ``app.state.quality_service``
    """

    resolved_config = config or QualityHttpConfig.from_env()
    resolved_service = service or QualityCheckService(
        settings=QualityCheckSettings(
            default_model_endpoint=resolved_config.model_endpoint,
            agentconf_db_path=resolved_config.agentconf_db_path,
            max_attempts=resolved_config.max_attempts,
        )
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """应用生命周期：启动时无额外动作，退出时关闭服务与任务库。"""

        try:
            yield
        finally:
            await resolved_service.aclose()

    app = FastAPI(
        title="ghrah quality",
        description="对不可变 Ability 快照执行能力包/技能质检的独立服务。",
        version="0.3.0",
        lifespan=lifespan,
    )
    origins = _cors_origins() if cors_origins is None else tuple(cors_origins)
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(origins),
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["*"],
        )
    app.include_router(
        create_router(
            resolved_service,
            config=resolved_config,
            project_store=project_store,
            ability_roots=ability_roots,
        )
    )
    app.state.quality_service = resolved_service
    return app
