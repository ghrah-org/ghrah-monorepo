# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""生成预览不进入事件重放，新订阅只拿到进行中的最后一帧。"""

from __future__ import annotations

from typing import Any

from ghrah.protocol.types import (
    CommandType,
    EventType,
    GenerationPreviewPayload,
    Message,
    SubscribePayload,
)

from ghrah.subject.server.connection_manager import ConnectionManager
from ghrah.subject.server.event_bus import EventBus
from ghrah.subject.server.router import ObserverRouter


class _Socket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def accept(self) -> None:
        return None

    async def send_json(self, message: dict[str, Any]) -> None:
        self.sent.append(message)


class _Engine:
    async def dispatch_observer_command(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {}


def _preview(agent_name: str, cursor: int, text: str, status: str) -> Message:
    return Message(
        type=EventType.GENERATION_PREVIEW.value,
        payload=GenerationPreviewPayload(
            project_id="p1",
            agent_id=f"id-{agent_name}",
            agent_name=agent_name,
            generation_id=f"gen-{agent_name}",
            room_id="room-1",
            cursor=cursor,
            text=text,
            status=status,  # type: ignore[arg-type]
        ),
    )


async def test_preview_is_absent_from_replay_and_subscribe_gets_latest_open_frame() -> None:
    manager = ConnectionManager()
    first = _Socket()
    second = _Socket()
    await manager.connect("s1", first)  # type: ignore[arg-type]
    await manager.connect("s2", second)  # type: ignore[arg-type]
    bus = EventBus(manager)
    router = ObserverRouter(manager, bus, engine=_Engine())

    await bus.publish(Message(type="task_created", payload={"task_id": "t-1"}))
    await bus.broadcast_ephemeral(_preview("writer", 1, "a", "open"))
    await bus.broadcast_ephemeral(_preview("writer", 2, "ab", "open"))
    await bus.broadcast_ephemeral(_preview("reader", 4, "other", "open"))

    assert [event["type"] for event in bus.event_store.replay_since(0)] == ["task_created"]
    writer_frames = [
        message
        for message in first.sent
        if message["type"] == "generation_preview" and message["payload"]["agent_name"] == "writer"
    ]
    assert [frame["payload"]["cursor"] for frame in writer_frames] == [1, 2]
    assert "seq_id" not in writer_frames[-1]
    retained = {
        (frame["payload"]["agent_name"], frame["payload"]["cursor"])
        for frame in bus.generation_preview_frames()
    }
    assert retained == {("writer", 2), ("reader", 4)}

    first.sent.clear()
    await router._handle_subscribe(
        Message(type=CommandType.SUBSCRIBE.value, payload=SubscribePayload(), request_id="r1"),
        "s1",
        "r1",
    )
    caught_up = [message for message in first.sent if message["type"] == "generation_preview"]
    caught = {
        (message["payload"]["agent_name"], message["payload"]["cursor"]) for message in caught_up
    }
    assert caught == {("writer", 2), ("reader", 4)}

    first.sent.clear()
    await router._handle_subscribe(
        Message(
            type=CommandType.SUBSCRIBE.value,
            payload=SubscribePayload(event_types=["task_created"]),
            request_id="r2",
        ),
        "s1",
        "r2",
    )
    assert [message for message in first.sent if message["type"] == "generation_preview"] == []

    await bus.broadcast_ephemeral(_preview("writer", 3, "ab", "completed"))
    assert all(
        frame["payload"]["agent_name"] != "writer" for frame in bus.generation_preview_frames()
    )
    second.sent.clear()
    await router._handle_subscribe(
        Message(
            type=CommandType.SUBSCRIBE.value,
            payload=SubscribePayload(agent_names=["writer"]),
            request_id="r3",
        ),
        "s2",
        "r3",
    )
    assert [message for message in second.sent if message["type"] == "generation_preview"] == []
    assert [event["type"] for event in bus.event_store.replay_since(0)] == ["task_created"]
