# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""WebSocket Observer endpoint built-in Subject unit."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from ghrah.protocol.types import CommandType, EventType, Message

from ghrah.subject.config import SubjectConfig
from ghrah.subject.evolution.router import create_router
from ghrah.subject.quality import QualityCheckService, QualityCheckSettings
from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.router import create_router as create_quality_router
from ghrah.subject.runtime.ouroboros_bridge import bridge_command
from ghrah.subject.runtime.service_keys import (
    OBSERVER_ENDPOINT,
    OBSERVER_EVENT_BUS,
    PROJECT_STORE,
)
from ghrah.subject.server.config import ObserverServerConfig
from ghrah.subject.server.connection_manager import ConnectionManager
from ghrah.subject.server.event_bus import EventBus
from ghrah.subject.server.router import ObserverRouter
from ghrah.subject.server.server import ObserverServer
from ghrah.subject.unit.base import SubjectUnit, UnitMeta

__all__ = ["WebSocketObserverEndpointUnit"]

logger = logging.getLogger(__name__)

# 高流量生成预览不进 EventStore。只转发 core 域，不登记 event/ 前缀。
_EPHEMERAL_CORE_EVENTS = frozenset({EventType.GENERATION_PREVIEW.value})


class _ObserverEventBusAdapter:
    """Service adapter exposing the Observer event bus as a typed bridge."""

    def __init__(self, event_bus: EventBus) -> None:
        self._event_bus = event_bus

    async def publish(self, event_type: str, payload: dict[str, Any]) -> int:
        return await self._event_bus.emit_core_event(Message(type=event_type, payload=payload))

    def subscribe(self, *args: Any, **kwargs: Any) -> Any:
        return self._event_bus.subscribe(*args, **kwargs)


class _EngineDispatchAdapter:
    """Minimal engine-shaped adapter: routes Observer commands via Ouroboros.

    ObserverRouter 仅消费 ``dispatch_observer_command``；鸭子适配零改
    ``server/``。``request_id``/``session_id`` 以 payload 副本合并注入
    （不改原 dict；``setdefault`` 尊重 payload 已有值，unit 层
    ``payload.get("request_id")`` 优先）。
    """

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    async def dispatch_observer_command(
        self,
        command: str,
        payload: dict[str, Any],
        request_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        enriched = dict(payload)
        if request_id is not None:
            enriched.setdefault("request_id", request_id)
        if session_id is not None and command != CommandType.TURN_ABORT.value:
            enriched.setdefault("session_id", session_id)
        return await bridge_command(self._ctx, command, enriched)


class WebSocketObserverEndpointUnit(SubjectUnit):
    """Composes the Observer WebSocket server components."""

    def __init__(
        self,
        config: SubjectConfig,
        observer_config: ObserverServerConfig | None = None,
    ) -> None:
        self._config = config
        self._observer_config = observer_config
        self._connection_manager: ConnectionManager | None = None
        self._observer_event_bus: EventBus | None = None
        # agent_id → project_id 归属缓存：权威在 ProjectStore，这里只做读侧加速，
        # 任一 project_* 事件到达时整体失效（见 _make_forwarder）。
        self._agent_project_cache: dict[str, str] = {}
        self._observer_event_bus_adapter: _ObserverEventBusAdapter | None = None
        self._router: ObserverRouter | None = None
        self._server: ObserverServer | None = None
        self._app: FastAPI | None = None
        self._meta = UnitMeta(
            name="websocket_observer_endpoint",
            provides=frozenset({OBSERVER_ENDPOINT, OBSERVER_EVENT_BUS}),
        )

    @property
    def meta(self) -> UnitMeta:
        return self._meta

    @property
    def app(self) -> FastAPI:
        if self._app is None:
            raise RuntimeError("WebSocketObserverEndpointUnit has not been initialized.")
        return self._app

    @property
    def connection_manager(self) -> ConnectionManager:
        if self._connection_manager is None:
            raise RuntimeError("WebSocketObserverEndpointUnit has not been initialized.")
        return self._connection_manager

    @property
    def observer_event_bus(self) -> EventBus:
        if self._observer_event_bus is None:
            raise RuntimeError("WebSocketObserverEndpointUnit has not been initialized.")
        return self._observer_event_bus

    @property
    def router(self) -> ObserverRouter:
        if self._router is None:
            raise RuntimeError("WebSocketObserverEndpointUnit has not been initialized.")
        return self._router

    async def init(self, ctx: Any) -> None:
        config = self._observer_config or ObserverServerConfig(log_level=self._config.log_level)
        connection_manager = ConnectionManager()
        cache = self._agent_project_cache

        async def resolve_agent_project(agent_id: str) -> str | None:
            """用 ProjectStore 的权威映射把 agent_id 解析成 project_id。"""
            cached = cache.get(agent_id)
            if cached:
                return cached
            try:
                store = ctx.get(PROJECT_STORE.name)
            except Exception:
                return None
            if store is None:
                return None
            try:
                project_id = await store.project_id_for_agent(agent_id)
            except Exception:
                logger.warning("agent→project 归属查询失败: %s", agent_id, exc_info=True)
                return None
            if project_id:
                cache[agent_id] = project_id
            return project_id

        observer_event_bus = EventBus(
            connection_manager,
            event_store_capacity=config.event_replay_capacity,
            agent_project_resolver=resolve_agent_project,
        )
        router = ObserverRouter(
            connection_manager,
            observer_event_bus,
            engine=_EngineDispatchAdapter(ctx),
        )
        server = ObserverServer(config, connection_manager, router, observer_event_bus)

        self._connection_manager = connection_manager
        self._observer_event_bus = observer_event_bus
        self._observer_event_bus_adapter = _ObserverEventBusAdapter(observer_event_bus)
        self._router = router
        self._server = server
        ability_roots: tuple[Any, ...] = ()
        install_root = self._config.ability.install_root
        roots: list[Any] = []
        if install_root:
            roots.append(install_root)
        roots.extend(self._config.ability.filesystem_roots)
        ability_roots = tuple(Path(root) for root in roots)
        self._app = _create_observer_app(
            config,
            server,
            connection_manager,
            ctx=ctx,
            ability_roots=ability_roots,
        )

        ctx.provide(OBSERVER_ENDPOINT.name, self)
        ctx.provide(OBSERVER_EVENT_BUS.name, self._observer_event_bus_adapter)
        # 事件统一（无通配订阅）：对 EventType 全集显式订阅两种前缀——
        # core 域（CoreUnit ``core:{type}``）与 subject 域（``event/{type}``），
        # 转发直接以订阅闭包事件名构造 WS Message（无信封解包）。
        for event_type in EventType:
            if event_type.value in _EPHEMERAL_CORE_EVENTS:
                ctx.on(
                    f"core:{event_type.value}",
                    self._make_ephemeral_forwarder(event_type.value),
                )
                continue
            ctx.on(f"core:{event_type.value}", self._make_forwarder(event_type.value))
            ctx.on(f"event/{event_type.value}", self._make_forwarder(event_type.value))

    def _make_forwarder(self, wire_type: str) -> Callable[[dict[str, Any]], Awaitable[None]]:
        """构造单事件转发闭包（wire_type = 协议层事件名字符串）。"""

        async def forward(payload: Any) -> None:
            if wire_type.startswith("project_"):
                # Project 归属的权威变了（增删 agent / 改 project），整体失效缓存。
                self._agent_project_cache.clear()
            await self.observer_event_bus.emit_core_event(
                Message(type=wire_type, payload=_payload_as_dict(payload))
            )

        return forward

    def _make_ephemeral_forwarder(
        self, wire_type: str
    ) -> Callable[[dict[str, Any]], Awaitable[None]]:
        """生成预览走不落库的广播。"""

        async def forward(payload: Any) -> None:
            normalized = _payload_as_dict(payload)
            # Core 不解释投递上下文；Room 归属在 Subject 边缘转换为 wire 字段。
            context = normalized.pop("delivery_context", None)
            normalized["room_id"] = (
                str(context.get("room_id") or "") if isinstance(context, Mapping) else ""
            )
            await self.observer_event_bus.broadcast_ephemeral(
                Message(type=wire_type, payload=normalized)
            )

        return forward

    async def start(self) -> None:
        """Start the Observer event bus.

        WebSocket 命令路由已在 ``init`` 经 ``_EngineDispatchAdapter`` 绑定
        到宿主 ctx（ctx.serial 分发）。
        """

        await self.observer_event_bus.start()

    async def stop(self) -> None:
        if self._observer_event_bus is not None:
            await self._observer_event_bus.stop()

    async def send_to_session(self, session_id: str, message: dict[str, Any]) -> None:
        await self.connection_manager.send_to(session_id, message)

    async def broadcast(self, message: dict[str, Any]) -> int:
        return await self.connection_manager.broadcast(message)


def _create_observer_app(
    config: ObserverServerConfig,
    server: ObserverServer,
    connection_manager: ConnectionManager,
    *,
    ctx: Any | None = None,
    ability_roots: tuple[Any, ...] = (),
) -> FastAPI:
    app = FastAPI(
        title="ghrah-subject-observer",
        description="ghrah-subject Observer WebSocket server",
        version="0.1.0",
        # 业务/元信息入口一律在 /api/v1 命名空间下；无前缀 GET 留给 Observer SPA。
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )

    async def websocket_endpoint(websocket: WebSocket) -> None:
        await server.handle_connection(websocket)

    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "active_sessions": connection_manager.connection_count,
        }

    async def meta() -> dict[str, str]:
        return {
            "name": "ghrah-subject-observer",
            "version": "0.1.0",
            "description": "ghrah-subject Observer WebSocket server",
        }

    app.websocket(config.ws_path)(websocket_endpoint)
    app.get("/api/v1/health")(health)
    app.get("/api/v1/meta")(meta)
    from ghrah.subject.evolution.service import EvolutionConfig, EvolutionService

    base = EvolutionConfig.from_env()
    instance_roots = tuple(Path(root) for root in ability_roots)
    # 全部字段都要显式带上：``from_env`` 还给 mode / install_root / api_token，
    # 漏传会让实例里「采纳/回退」报未配置安装根、token 校验静默失效。
    # 安装根以实例能力根为准（装配层注入的首项就是 <实例>/ability）；
    # env 默认值指向 workbench，跨实例采纳会把候选装到别的实例目录。
    service_config = EvolutionConfig(
        root=base.root,
        default_model=base.default_model,
        projects_root=base.projects_root,
        ability_roots=instance_roots or base.ability_roots,
        install_root=instance_roots[0] if instance_roots else base.install_root,
        mode=base.mode,
        api_token=base.api_token,
    )

    def _lookup(name: str) -> Any | None:
        """在上下文里取服务；观测端先于 Core/Project 单元装配，取值可能为空。"""

        if ctx is None:
            return None
        try:
            return ctx.get(name, strict=False)
        except Exception:
            return None

    project_store = _lookup(PROJECT_STORE.name)
    service = EvolutionService(
        service_config,
        project_store=project_store,
        # 装配时还没有 Project 时留 provider，请求时再回查一次。
        project_store_provider=lambda: _lookup(PROJECT_STORE.name),
    )
    from ghrah.subject.evolution.worker import EvolutionWorker

    worker = EvolutionWorker(service)

    @asynccontextmanager
    async def evolution_lifespan(_: FastAPI) -> AsyncIterator[None]:
        import os

        if os.environ.get("GHRAH_EVOLUTION_WORKER_MODE", "inline") != "external":
            worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app.include_router(create_router(service))
    # ── 质量检查（evolution 之后装配；任务库与执行器生命周期归本 app）──
    quality_config = QualityHttpConfig.from_env()
    quality_service = QualityCheckService(
        settings=QualityCheckSettings(
            default_model_endpoint=quality_config.model_endpoint,
            agentconf_db_path=quality_config.agentconf_db_path,
            max_attempts=quality_config.max_attempts,
        )
    )

    @asynccontextmanager
    async def observer_lifespan(_: FastAPI) -> AsyncIterator[None]:
        # 先启动 evolution 的后台 worker；退出时先关质量检查、再停 worker。
        async with evolution_lifespan(_):
            try:
                yield
            finally:
                await quality_service.aclose()

    app.router.lifespan_context = observer_lifespan
    # 质量检查按 Ability 身份创建任务时复用实例能力根；未装配时退回 workbench 默认安装根。
    quality_ability_roots = instance_roots or (Path("~/.ghrah/workbench/ability").expanduser(),)
    app.include_router(
        create_quality_router(
            quality_service,
            config=quality_config,
            project_store=project_store,
            ability_roots=quality_ability_roots,
        )
    )
    # 本地 web dev server 跨端口访问管理面；生产同源部署不需要 CORS。
    import os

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
    # 过渡别名：ghrah-toolchain 的 dev/生命周期仍探测无前缀 /health。
    # 待工具链切到 /api/v1/health 后删除（基线切换阶段，见 T0 任务书）。
    app.get("/health", deprecated=True, include_in_schema=False)(health)
    return app


def _payload_as_dict(payload: Any) -> dict[str, Any]:
    if payload is None:
        return {}
    if isinstance(payload, Mapping):
        return dict(payload)
    model_dump = getattr(payload, "model_dump", None)
    if callable(model_dump):
        result = model_dump()
        if isinstance(result, Mapping):
            return dict(result)
    return {"value": payload}
