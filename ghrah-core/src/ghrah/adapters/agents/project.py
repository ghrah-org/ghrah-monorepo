"""把项目 Agent 查询接到当前 Core 管理宿主的领域对象。"""

from typing import Any

from ghrah.legacy.communication.records import BranchTarget, DeliveryView, RoomAddress
from ghrah.legacy.core import Core


class ProjectAgentQueryAdapter:
    """只读取项目所需的配置、用量、分支与投递。"""

    def __init__(self, core: Core) -> None:
        self._core = core

    def model(self, agent_id: str) -> dict:
        """读取接纳版本和模型入口。"""
        record = self._core.agents.get(agent_id)
        return {"config_revision": record.config_revision, "model_endpoint": record.model_endpoint}

    def usage(self, agent_id: str, window: str, room_id: str | None) -> dict:
        """按窗口读取用量。"""
        return self._core.usage.summary(agent_id, window, room_id)

    def directory(
        self, agent_id: str, *, after: str | None, limit: int, branch_id: str | None, order: str
    ) -> tuple[tuple[Any, dict], ...]:
        """查询分支及活动时间。"""
        return self._core.action_chains.directory(
            agent_id, after=after, limit=limit, branch_id=branch_id, order=order
        )

    def branch_turns(
        self, target: BranchTarget, room: RoomAddress | None, *, before: int | None, limit: int
    ) -> tuple[DeliveryView, ...]:
        """按分支与房间读取轮次。"""
        return self._core.messages.branch_turns(target, room, before=before, limit=limit)
