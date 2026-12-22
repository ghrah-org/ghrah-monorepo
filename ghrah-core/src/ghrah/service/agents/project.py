"""项目 Agent 的配置、分支目录、对话及用量查询。"""

import re
from dataclasses import asdict

from ghrah.entity import ActionOutcome
from ghrah.legacy.agents.service.action_chain import init_id
from ghrah.legacy.communication.records import (
    BranchTarget,
    RoomAddress,
)
from ghrah.legacy.errors import CoreError
from ghrah.ports.management import ProjectAgentQueryPort
from ghrah.service.agents.views import PAGE_SIZE, branch_cursor, history_before
from ghrah.service.messages.room_views import turn_page


def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise CoreError("INVALID_ARGUMENT", "Project Agent 标识无效")
    return value


class ProjectAgentQueryService:
    """在受信的项目范围内投影管理读面。"""

    def __init__(self, queries: ProjectAgentQueryPort) -> None:
        self._queries = queries

    def model(self, *, agent_id: str) -> ActionOutcome:
        """向受管进程提供接纳所需的配置修订。"""
        return ActionOutcome(self._queries.model(agent_id))

    def branch_directory(
        self,
        *,
        agent_id: str,
        cursor: str | None = None,
        branch_id: str | None = None,
        order: str = "id",
    ) -> ActionOutcome:
        """按 Agent 或确切的分支地址读取目录。"""
        rows = self._queries.directory(
            agent_id, after=cursor, limit=PAGE_SIZE + 1, branch_id=branch_id, order=order
        )
        items = []
        for branch, activity in rows[:PAGE_SIZE]:
            item = asdict(branch)
            del item["agent_id"]
            items.append({**item, **activity})
        next_cursor = branch_cursor(order, items[-1]) if len(rows) > PAGE_SIZE else None
        return ActionOutcome(
            {"items": items, "next_cursor": next_cursor, "init_node_id": init_id(agent_id)},
            "NO_EFFECT",
        )

    def branch_transcript(
        self,
        *,
        project_id: str | None = None,
        agent_id: str,
        branch_id: str,
        room_id: str | None = None,
        before: str | None = None,
    ) -> ActionOutcome:
        """分页读取一条分支可见的对话。"""
        if room_id is not None and project_id is None:
            raise CoreError("INVALID_ARGUMENT", "Room 对话需要项目标识")
        room = RoomAddress(project_id, room_id) if room_id is not None else None
        return ActionOutcome(
            turn_page(
                self._queries.branch_turns(
                    BranchTarget(agent_id, branch_id),
                    room,
                    before=history_before(before),
                    limit=PAGE_SIZE + 1,
                )
            ),
            "NO_EFFECT",
        )

    def usage(
        self, *, agent_id: str, window: str = "7d", room_id: str | None = None
    ) -> ActionOutcome:
        """汇总指定项目 Agent 的模型用量。"""
        room = _id(room_id) if room_id is not None else None
        return ActionOutcome(self._queries.usage(agent_id, window, room), "NO_EFFECT")
