# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from ghrah.core.events import GenerationPreviewEvent
from ghrah.core.unit import _core_event_to_dict
from ghrah.protocol.types import EventType, GenerationPreviewPayload
from ouroboros import Context  # type: ignore[import-untyped]
from ouroboros_testutil import wait_active

from ghrah.subject.config import SubjectConfig
from ghrah.subject.runtime.ouroboros_bridge import mount_unit
from ghrah.subject.runtime.service_keys import (
    OBSERVER_ENDPOINT,
    OBSERVER_EVENT_BUS,
    PROJECT_STORE,
)
from ghrah.subject.server.config import ObserverServerConfig
from ghrah.subject.server.connection_manager import ConnectionManager
from ghrah.subject.server.event_bus import EventBus
from ghrah.subject.server.router import ObserverRouter
from ghrah.subject.units.websocket_observer_endpoint import (
    WebSocketObserverEndpointUnit,
    _EngineDispatchAdapter,
)


async def test_observer_endpoint_composes_existing_server_components() -> None:
    config = SubjectConfig()
    unit = WebSocketObserverEndpointUnit(
        config,
        observer_config=ObserverServerConfig(ws_path="/observer"),
    )

    async with Context() as ctx:
        fiber = ctx.plugin(mount_unit(unit))
        await wait_active(fiber)

        assert isinstance(unit.connection_manager, ConnectionManager)
        assert isinstance(unit.observer_event_bus, EventBus)
        assert isinstance(unit.router, ObserverRouter)
        assert ctx.get(OBSERVER_ENDPOINT.name) is unit
        assert ctx.get(OBSERVER_EVENT_BUS.name) is not unit.observer_event_bus
        assert any(getattr(route, "path", None) == "/observer" for route in unit.app.routes)


async def test_unified_events_forward_to_observer_event_bus() -> None:
    config = SubjectConfig()
    unit = WebSocketObserverEndpointUnit(config)

    async with Context() as ctx:
        fiber = ctx.plugin(mount_unit(unit))
        await wait_active(fiber)

        # 事件统一：core 域（core:{type}）与 subject 域（event/{type}）双前缀直发
        # Agent 作用域事件必须携带非空 project_id/agent_id，否则被转发守卫丢弃
        ctx.emit(
            "core:agent_spawned",
            {"name": "agent-a", "project_id": "p1", "agent_id": "a1"},
        )
        ctx.emit("event/task_created", {"task_id": "t-1"})
        ctx.emit(
            f"core:{EventType.HITL_REQUEST.value}",
            {
                "promise_id": "promise-1",
                "agent_name": "agent-a",
                "project_id": "p1",
                "agent_id": "a1",
                "ability_name": "write_file",
                "tool_args": {"file_path": "notes.md"},
            },
        )

        # emit 将 async forward 回调调度为后台任务，轮询至三条事件落库
        events: list[dict[str, Any]] = []
        for _ in range(200):
            events = unit.observer_event_bus.event_store.replay_since(0)
            if len(events) >= 3:
                break
            await asyncio.sleep(0.01)

        assert events[0]["type"] == "agent_spawned"
        assert events[0]["payload"] == {
            "name": "agent-a",
            "agent_name": "agent-a",
            "project_id": "p1",
            "agent_id": "a1",
        }
        assert events[1]["type"] == "task_created"
        assert events[1]["payload"]["task_id"] == "t-1"
        assert events[2]["type"] == EventType.HITL_REQUEST.value
        assert events[2]["payload"]["promise_id"] == "promise-1"
        assert events[2]["payload"]["agent_name"] == "agent-a"


async def test_observer_event_bus_service_adapter_publishes_wire_event() -> None:
    config = SubjectConfig()
    unit = WebSocketObserverEndpointUnit(config)

    async with Context() as ctx:
        fiber = ctx.plugin(mount_unit(unit))
        await wait_active(fiber)

        adapter = ctx.get(OBSERVER_EVENT_BUS.name)

        count = await adapter.publish(
            "agent_terminated",
            {"name": "agent-a", "project_id": "p1", "agent_id": "a1"},
        )

        assert count == 0
        events = unit.observer_event_bus.event_store.replay_since(0)
        assert events[-1]["type"] == "agent_terminated"
        assert events[-1]["payload"] == {
            "name": "agent-a",
            "agent_name": "agent-a",
            "project_id": "p1",
            "agent_id": "a1",
        }


async def test_unattributed_agent_scoped_events_are_dropped_and_counted() -> None:
    """Agent 作用域事件缺失 project_id/agent_id → 丢弃 + 计数，不落库。"""
    config = SubjectConfig()
    unit = WebSocketObserverEndpointUnit(config)

    async with Context() as ctx:
        fiber = ctx.plugin(mount_unit(unit))
        await wait_active(fiber)

        # 无任何归属
        ctx.emit("core:agent_terminated", {"name": "agent-a"})
        # 只有 project_id，缺 agent_id
        ctx.emit("core:action_chain_updated", {"project_id": "p1"})
        # 非 Agent 作用域事件不受影响
        ctx.emit("event/task_created", {"task_id": "t-1"})

        events: list[dict[str, Any]] = []
        for _ in range(200):
            events = unit.observer_event_bus.event_store.replay_since(0)
            if events:
                break
            await asyncio.sleep(0.01)

        # 只剩非 Agent 作用域事件；被丢弃的事件永不落库
        assert [e["type"] for e in events] == ["task_created"]
        assert unit.observer_event_bus.dropped_unattributed_events == 2


async def test_agent_scoped_event_is_attributed_via_project_store() -> None:
    """端点解析器接线：Core 事件缺 project_id 时用 PROJECT_STORE 反查补齐。"""

    class FakeProjectStore:
        async def project_id_for_agent(self, agent_id: str) -> str | None:
            return "p1" if agent_id == "a" * 32 else None

    config = SubjectConfig()
    unit = WebSocketObserverEndpointUnit(config)

    async with Context() as ctx:
        ctx.provide(PROJECT_STORE.name, FakeProjectStore())
        fiber = ctx.plugin(mount_unit(unit))
        await wait_active(fiber)

        ctx.emit("core:agent_response", {"agent_id": "a" * 32, "agent_name": "planner"})

        events: list[dict[str, Any]] = []
        for _ in range(200):
            events = unit.observer_event_bus.event_store.replay_since(0)
            if events:
                break
            await asyncio.sleep(0.01)

        assert [e["type"] for e in events] == ["agent_response"]
        assert events[0]["payload"]["project_id"] == "p1"
        assert unit.observer_event_bus.dropped_unattributed_events == 0


async def test_observer_preserves_project_agent_scope_for_subject_router() -> None:
    class ContextStub:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any]]] = []

        async def serial(self, topic: str, payload: dict[str, Any]) -> dict[str, Any]:
            self.calls.append((topic, payload))
            return {"success": True, "data": {"routed": True}, "error": None}

    ctx = ContextStub()
    adapter = _EngineDispatchAdapter(ctx)
    result = await adapter.dispatch_observer_command(
        "send_message",
        {
            "project_id": "p1",
            "agent_id": "b" * 32,
            "target": "planner",
            "content": "resume",
        },
    )

    assert result["success"] is True
    assert ctx.calls == [
        (
            "command/send_message",
            {
                "project_id": "p1",
                "agent_id": "b" * 32,
                "target": "planner",
                "content": "resume",
            },
        )
    ]


def _http_paths(app: Any) -> set[str]:
    return {
        route.path
        for route in app.routes
        if getattr(route, "path", None) and route.__class__.__name__ == "APIRoute"
    }


async def test_observer_app_http_routes_live_under_api_v1() -> None:
    """Subject 边缘只提供 /api/v1 下的 HTTP 入口；无前缀 GET 留给 Observer。

    /health 为过渡别名：ghrah-toolchain 仍探测它；切到 /api/v1/health 后删除。
    """
    config = SubjectConfig()
    unit = WebSocketObserverEndpointUnit(config)

    async with Context() as ctx:
        fiber = ctx.plugin(mount_unit(unit))
        await wait_active(fiber)
        app = unit.app
        paths = _http_paths(app)

        assert "/api/v1/health" in paths
        assert "/api/v1/meta" in paths
        assert "/" not in paths
        assert app.openapi_url == "/api/v1/openapi.json"
        assert app.docs_url is None
        assert app.redoc_url is None

        client = TestClient(app)
        assert client.get("/api/v1/health").json()["status"] == "ok"
        meta = client.get("/api/v1/meta").json()
        assert meta["name"] == "ghrah-subject-observer"
        assert client.get("/api/v1/openapi.json").status_code == 200
        assert client.get("/").status_code == 404
        assert client.get("/docs").status_code == 404
        # 过渡别名仍可用（带 deprecation 标记），供工具链就绪探测
        assert client.get("/health").json()["status"] == "ok"


async def test_generation_preview_is_broadcast_without_entering_event_store() -> None:
    config = SubjectConfig()
    unit = WebSocketObserverEndpointUnit(config)

    async with Context() as ctx:
        fiber = ctx.plugin(mount_unit(unit))
        await wait_active(fiber)
        bus = unit.observer_event_bus
        ctx.emit(
            "core:generation_preview",
            {
                "agent_name": "writer",
                "project_id": "p1",
                "agent_id": "a1",
                "generation_id": "g1",
                "delivery_context": {"room_id": "r1", "message_manager": True},
                "cursor": 1,
                "text": "hello",
                "status": "open",
            },
        )
        frames: list[dict[str, Any]] = []
        for _ in range(200):
            frames = bus.generation_preview_frames()
            if frames:
                break
            await asyncio.sleep(0.01)

        assert bus.event_store.replay_since(0) == []
        assert frames[0]["type"] == EventType.GENERATION_PREVIEW.value
        assert frames[0]["payload"]["text"] == "hello"
        assert frames[0]["payload"]["room_id"] == "r1"
        assert "delivery_context" not in frames[0]["payload"]
        assert "seq_id" not in frames[0]

        ctx.emit(
            "core:generation_preview",
            {
                "agent_name": "writer",
                "project_id": "p1",
                "agent_id": "a1",
                "generation_id": "g1",
                "delivery_context": {"room_id": "r1", "message_manager": True},
                "cursor": 2,
                "text": "hello",
                "status": "completed",
            },
        )
        for _ in range(200):
            if not bus.generation_preview_frames():
                break
            await asyncio.sleep(0.01)

        assert bus.generation_preview_frames() == []
        assert bus.event_store.replay_since(0) == []


@pytest.mark.parametrize("room_id", ["first-room", "second-room", ""])
@pytest.mark.parametrize("status", ["open", "completed", "cancelled", "failed"])
async def test_generation_context_is_adapted_to_room_wire_payload(
    room_id: str, status: str
) -> None:
    """原生 Core 事件经 Subject 补齐 Room，内部上下文不泄漏给客户端。"""
    from unittest.mock import AsyncMock

    socket = AsyncMock()
    manager = ConnectionManager()
    await manager.connect("client", socket)
    unit = WebSocketObserverEndpointUnit(SubjectConfig())
    unit._observer_event_bus = EventBus(manager)
    event = GenerationPreviewEvent(
        agent_name="writer",
        generation_id="generation",
        delivery_context={"room_id": room_id, "message_manager": True},
        cursor=1,
        text="answer",
        status=status,
    )
    wire_type, payload = _core_event_to_dict(event)
    payload.update(project_id="project", agent_id="agent")
    assert "room_id" not in payload

    await unit._make_ephemeral_forwarder(wire_type)(payload)

    sent = socket.send_json.call_args.args[0]
    preview = GenerationPreviewPayload.model_validate(sent["payload"])
    assert preview.room_id == room_id
    assert preview.status == status
    assert preview.generation_id == event.generation_id
    assert preview.text == "answer"
    assert "delivery_context" not in sent["payload"]
    assert payload["delivery_context"] == {"room_id": room_id, "message_manager": True}
    assert unit.observer_event_bus.event_store.replay_since(0) == []
