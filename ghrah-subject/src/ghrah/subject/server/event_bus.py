"""事件总线。

管理事件向 Observer 连接的推送，支持按 Agent 和事件类型过滤订阅。
包含 EventStore 用于新连接的事件重放。
"""

from __future__ import annotations

import logging
from collections import deque
from typing import Any

from ghrah.protocol.types import (
    AGENT_SCOPED_EVENT_TYPES,
    EventType,
    Message,
    payload_agent_name,
)

from ghrah.subject.server.connection_manager import ConnectionManager

logger = logging.getLogger(__name__)


class EventStore:
    """环形事件缓冲区，支持按 seq_id 重放。"""

    def __init__(self, capacity: int = 1000) -> None:
        self._capacity = capacity
        self._buffer: deque[tuple[int, dict[str, Any]]] = deque()
        self._seq_counter: int = 0

    def store(self, event_dict: dict[str, Any]) -> int:
        self._seq_counter += 1
        self._buffer.append((self._seq_counter, event_dict))
        while len(self._buffer) > self._capacity:
            self._buffer.popleft()
        return self._seq_counter

    def replay_since(self, last_seq_id: int) -> list[dict[str, Any]]:
        return [evt for seq, evt in self._buffer if seq > last_seq_id]


class EventBus:
    """Observer 事件总线。

    负责：
        - 接收来自 Core 转发的事件和本地事件
        - 根据订阅关系过滤并推送给 Observer 连接
        - 支持事件重放（新 Observer 连接后获取历史事件）
    """

    def __init__(
        self,
        connection_manager: ConnectionManager,
        event_store_capacity: int = 1000,
    ) -> None:
        self._connection_manager = connection_manager
        self._running = False
        self.event_store = EventStore(capacity=event_store_capacity)
        # 进行中的生成预览：每个 project+agent 只留最后一帧全文。终态不保留，
        # 避免重连时和已经落账的房间日志叠成两份。
        self._generation_previews: dict[str, dict[str, Any]] = {}
        # Agent 作用域事件缺失 project_id/agent_id 被丢弃的计数（诊断口径，
        # 供健康检查/metrics 消费；正常应为 0，增长说明存在漏归属的生产者）。
        self.dropped_unattributed_events = 0

    async def start(self) -> None:
        self._running = True
        logger.info("Observer EventBus started")

    async def stop(self) -> None:
        self._running = False
        logger.info("Observer EventBus stopped")

    def subscribe(
        self,
        session_id: str,
        agent_names: list[str] | None = None,
        event_types: list[str] | None = None,
    ) -> None:
        """为指定 session 订阅事件（委托 ConnectionManager）。"""
        self._connection_manager.subscribe(
            session_id=session_id,
            agent_names=agent_names,
            event_types=event_types,
        )

    def unsubscribe(
        self,
        session_id: str,
        agent_names: list[str] | None = None,
        event_types: list[str] | None = None,
    ) -> None:
        """为指定 session 取消订阅事件（委托 ConnectionManager）。"""
        self._connection_manager.unsubscribe(
            session_id=session_id,
            agent_names=agent_names,
            event_types=event_types,
        )

    async def publish(self, event: Message) -> int:
        """发布事件到所有订阅的 Observer 连接。

        Args:
            event: 事件消息

        Returns:
            成功推送的连接数
        """
        event_type = event.type
        agent_name = payload_agent_name(event.payload)

        message_dict = event.model_dump_with_timestamp()

        seq_id = self.event_store.store(message_dict)
        message_dict["seq_id"] = seq_id

        sent_count = await self._connection_manager.broadcast(
            message=message_dict,
            agent_name=agent_name,
            event_type=event_type,
        )

        logger.info(
            "Event '%s' published to %d Observer sessions (agent=%s)",
            event_type,
            sent_count,
            agent_name,
        )
        return sent_count

    async def emit(
        self,
        event_type: EventType,
        payload: dict[str, Any],
    ) -> int:
        """便捷方法：创建并发布事件。"""
        event = Message(
            type=event_type.value,
            payload=payload,
        )
        return await self.publish(event)

    async def emit_hitl_request(
        self,
        promise_id: str,
        agent_name: str,
        ability_name: str,
        tool_args: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> int:
        """发布 hitl_request 事件到 Observer。"""
        from ghrah.protocol.types import HITLRequestPayload

        event = Message(
            type=EventType.HITL_REQUEST.value,
            payload=HITLRequestPayload(
                promise_id=promise_id,
                agent_name=agent_name,
                ability_name=ability_name,
                tool_args=tool_args or {},
                context=context or {},
            ),
        )
        return await self.publish(event)

    async def broadcast_ephemeral(self, event: Message) -> int:
        """把生成预览推给当前订阅者，不写入 EventStore，也不分配 seq_id。

        进行中的快照按 agent 覆盖。``completed`` / ``cancelled`` / ``failed``
        只通知当前连接，随后丢掉保留帧。
        """
        from ghrah.protocol.types import BaseModel

        payload = event.payload
        if isinstance(payload, BaseModel):
            payload = payload.model_dump()
        if not isinstance(payload, dict):
            return 0
        agent_name = str(payload.get("agent_name") or "")
        if not agent_name:
            return 0
        message_dict = event.model_dump_with_timestamp()
        message_dict.pop("seq_id", None)
        key = f"{payload.get('project_id') or ''}:{agent_name}"
        if payload.get("status") == "open":
            self._generation_previews[key] = message_dict
        else:
            self._generation_previews.pop(key, None)
        logger.debug(
            "Ephemeral '%s' for agent=%s status=%s cursor=%s",
            event.type,
            agent_name,
            payload.get("status"),
            payload.get("cursor"),
        )
        return await self._connection_manager.broadcast(
            message=message_dict,
            agent_name=agent_name,
            event_type=str(event.type),
        )

    def generation_preview_frames(
        self,
        agent_names: list[str] | None = None,
        event_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """订阅建立后应补发的进行中预览。终态帧不在这里。"""
        if event_types is not None and EventType.GENERATION_PREVIEW.value not in event_types:
            return []
        frames: list[dict[str, Any]] = []
        for frame in self._generation_previews.values():
            payload = frame.get("payload") or {}
            name = payload.get("agent_name")
            if agent_names is None or "*" in agent_names or name in agent_names:
                frames.append(frame)
        return frames

    async def emit_core_event(self, event: Message) -> int:
        """转发来自 Core 的事件到 Observer。

        用于将从 Core 连接收到的事件（agent_spawned 等）转发给 Observer。
        将 payload 中 "name" 键映射为 "agent_name" 以确保订阅过滤正常工作。

        Agent 作用域事件（AGENT_SCOPED_EVENT_TYPES）缺失非空
        project_id/agent_id 时丢弃并计数——不猜测归属，防止污染 Observer
        侧的 Project 分桶。
        """
        from ghrah.protocol.types import BaseModel

        payload = event.payload
        if isinstance(payload, BaseModel):
            payload = payload.model_dump()
        if not isinstance(payload, dict):
            payload = {}
        else:
            payload = dict(payload)
        if event.type in AGENT_SCOPED_EVENT_TYPES and (
            not str(payload.get("project_id") or "") or not str(payload.get("agent_id") or "")
        ):
            self.dropped_unattributed_events += 1
            logger.warning(
                "Dropped unattributed core event '%s' (missing project_id/agent_id)",
                event.type,
            )
            return 0
        if "agent_name" not in payload and "name" in payload:
            payload["agent_name"] = payload["name"]
        event = Message(type=event.type, payload=payload)
        logger.info(
            "Emitting core event to Observer: type=%s agent=%s",
            event.type,
            payload.get("agent_name") or payload.get("name", ""),
        )
        return await self.publish(event)
