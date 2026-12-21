"""受信 Subject 与 Init 调用的 Core Project Agent 端口。"""

import re
from dataclasses import asdict
from inspect import signature

from ghrah.ability_management.ability_api import AbilityApi
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.service.action_chain import init_id
from ghrah.legacy.agents.service.scheduler import AgentScheduler
from ghrah.legacy.communication.records import (
    BranchTarget,
    RoomAddress,
)
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.agent_manager import AgentManager
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.manager_contract import (
    BRANCH_DEFAULT,
    BRANCH_DIRECTORY,
    BRANCH_TRANSCRIPT,
    MANAGER_ACTIONS,
)
from ghrah.service.agents import AgentChainQueryService
from ghrah.service.agents.views import PAGE_SIZE, branch_cursor, history_before
from ghrah.service.messages.room_views import turn_page
from ghrah_kernel.provider import ProviderResult

ACTIONS = (
    "project_agent_model",
    "project_agent_usage",
    BRANCH_TRANSCRIPT,
    *MANAGER_ACTIONS,
    BRANCH_DEFAULT,
    BRANCH_DIRECTORY,
)


def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise CoreError("INVALID_ARGUMENT", "Project Agent 标识无效")
    return value


class ProjectAgents:
    """将 Core 持久身份与 Init 核定的 Agent 运行实例衔接。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        *,
        abilities: AbilityApi | None = None,
        scheduler: AgentScheduler | None = None,
        queries: AgentChainQueryService | None = None,
    ) -> None:
        self._core = core
        self._handlers = {
            "project_agent_model": self.model,
            "project_agent_usage": self.usage,
            BRANCH_TRANSCRIPT: self.branch_transcript,
        }
        self._handlers.update(
            AgentManager(
                core,
                abilities or AbilityApi(core, library),
                scheduler,
                queries=queries,
            ).handlers()
        )
        self._handlers[BRANCH_DIRECTORY] = self.branch_directory

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """严格分发受信 Agent 请求。"""
        handler = self._handlers[action]
        try:
            signature(handler).bind(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Core Agent 请求参数无效") from exc
        if "agent_id" in arguments:
            self._core.agents.require_owner(SUBJECT_PRINCIPAL, arguments["agent_id"])
        return handler(**arguments)

    def model(self, *, agent_id: str) -> ProviderResult:
        """向受管 Worker 提供本次进程接纳所需的配置修订。"""
        record = self._core.agents.get(agent_id)
        return ProviderResult(
            {"config_revision": record.config_revision, "model_endpoint": record.model_endpoint},
            "NO_EFFECT",
        )

    def branch_directory(
        self,
        *,
        agent_id: str,
        cursor: str | None = None,
        branch_id: str | None = None,
        order: str = "id",
    ) -> ProviderResult:
        """按 Agent 或确切的分支地址读取目录。"""
        rows = self._core.action_chains.directory(
            agent_id, after=cursor, limit=PAGE_SIZE + 1, branch_id=branch_id, order=order
        )
        items = []
        for branch, activity in rows[:PAGE_SIZE]:
            item = asdict(branch)
            del item["agent_id"]
            items.append({**item, **activity})
        next_cursor = branch_cursor(order, items[-1]) if len(rows) > PAGE_SIZE else None
        return ProviderResult(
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
    ) -> ProviderResult:
        """分页读取一条分支可见的对话。"""
        if room_id is not None and project_id is None:
            raise CoreError("INVALID_ARGUMENT", "Room 对话需要项目标识")
        room = RoomAddress(project_id, room_id) if room_id is not None else None
        return ProviderResult(
            turn_page(
                self._core.messages.branch_turns(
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
    ) -> ProviderResult:
        """汇总指定项目 Agent 的模型用量。"""
        room = _id(room_id) if room_id is not None else None
        return ProviderResult(self._core.usage.summary(agent_id, window, room), "NO_EFFECT")
