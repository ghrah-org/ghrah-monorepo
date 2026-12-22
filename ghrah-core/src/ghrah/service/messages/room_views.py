"""Room 轮次读取的纯投影：摘要、详情与受字节预算约束的分页。"""

import json
from typing import Any

from ghrah.legacy.communication.queries import RoomToolStatus
from ghrah.legacy.communication.records import DeliveryView
from ghrah.service.agents.views import (
    PAGE_SIZE,
    turn_control_wire,
    turn_wire,
)

PAGE_BYTES = 36_000


def encode_room_payload(value: Any) -> bytes:
    """按稳定 UTF-8 JSON 编码 Room 详情载荷，保持分块摘要与旧协议一致。"""
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def turn_summary(turn: DeliveryView) -> dict:
    """保留稳定导航字段，正文和状态列表由详情端口读取。"""

    def preview(value: str) -> str:
        return value[:128] + ("…" if len(value) > 128 else "")

    delivery, message, reply = turn.delivery, turn.message, turn.reply
    return {
        **turn_control_wire(turn),
        "sequence": str(delivery.sequence),
        "message_id": message.message_id,
        "client_request_id": message.client_request_id,
        "text": preview(message.text),
        "submitted_at": delivery.submitted_at,
        "started_at": delivery.started_at,
        "finished_at": delivery.finished_at,
        "reply": {"message_id": reply.message_id, "text": preview(reply.text)} if reply else None,
        "detail_pending": True,
    }


def turn_detail_wire(turn, tools, inputs) -> dict:
    """在同一个详情版本下包含原始消息和可观察状态。"""
    item = turn_wire(turn)
    if turn.delivery.position != 0:
        return item
    if statuses := tools.get(turn.turn_id):
        item["tool_calls"] = statuses
    if turn.turn_id in inputs:
        item["human_input"] = inputs[turn.turn_id]
    return item


def turn_page(
    rows: tuple[DeliveryView, ...],
    *,
    tools: dict[str, list[RoomToolStatus]] | None = None,
    inputs: dict[str, dict] | None = None,
    summary: bool = False,
) -> dict:
    """返回按时间正序的一页轮次，并限制返回体积。"""
    page = []
    remaining = PAGE_BYTES
    for row in rows:
        item = turn_summary(row) if summary else turn_detail_wire(row, tools or {}, inputs or {})
        size = len(encode_room_payload(item))
        if size > PAGE_BYTES:
            item = turn_summary(row)
            size = len(encode_room_payload(item))
        if len(page) == PAGE_SIZE or size > remaining:
            break
        page.append(item)
        remaining -= size
    return {
        "turns": page[::-1],
        "next_before": page[-1]["sequence"] if len(rows) > len(page) else None,
    }
