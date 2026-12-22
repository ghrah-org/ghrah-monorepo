"""按位置分页读取事件，页尾可以落在一次提交中间。"""

from dataclasses import asdict

from ghrah.legacy.agents.service.chain_records import validate_event_page

from .ports import EventReader


def event_page(reader: EventReader, agent_id: str, through: int, after: int, limit: int) -> dict:
    """仅在还有后续事件时返回下一页的排他游标。"""
    validate_event_page(after, through, limit)
    rows = reader.events(agent_id, after, through, limit)
    return {
        "agent_id": agent_id,
        "through": through,
        "events": [asdict(row) for row in rows],
        "next_after": rows[-1].position if rows and rows[-1].position < through else None,
    }
