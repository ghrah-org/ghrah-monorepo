"""Core 的 Project Agent 执行链读取和能力管理投影。"""

from dataclasses import asdict
from functools import partial

from ghrah.ability.records import ToolRef
from ghrah.agents.action_chain import ActionNode
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import identifier
from ghrah_kernel.provider import ProviderResult

from ..agent_manager_contract import (
    ABILITY_LIST,
    ABILITY_WRITES,
    CHAIN_BRANCHES,
    CHAIN_HISTORY,
    CHAIN_NODE,
)
from .ability_api import AbilityApi
from .room_messages import PAGE_SIZE, history_before


def session_room(
    core: Core, project_id: str, agent_id: str, session_id: str, room_id: str | None
) -> tuple[str, str] | None:
    """同时核对 Core 的 Project、Agent、Session 和 Room 归属。"""
    identifier(project_id, "项目标识")
    identifier(agent_id, "Agent 标识")
    identifier(session_id, "会话标识")
    if room_id is not None:
        identifier(room_id, "Room 标识")
    core.agents.project_agent(project_id, agent_id)
    session = core.agents.session(agent_id, session_id)
    scope = (project_id, room_id) if room_id is not None else None
    if session.room_scope != scope:
        raise CoreError("SESSION_NOT_FOUND", "Agent 的会话不存在")
    return scope


class AgentManager:
    """复用 Core 链读取与 Ability 权威，核定项目作用域。"""

    def __init__(self, core: Core, abilities: AbilityApi) -> None:
        self._core, self._abilities = core, abilities

    def handlers(self) -> dict:
        """登记管理读面与已存在的能力管理操作。"""
        return {
            CHAIN_BRANCHES: self.branches,
            CHAIN_HISTORY: self.history,
            CHAIN_NODE: self.node,
            ABILITY_LIST: self.abilities,
            **{
                name: partial(self.ability_write, action) for name, action in ABILITY_WRITES.items()
            },
        }

    def branches(
        self, *, project_id: str, agent_id: str, session_id: str, room_id: str | None = None
    ) -> ProviderResult:
        """返回该会话的链分支和分支头。"""
        session_room(self._core, project_id, agent_id, session_id, room_id)
        rows = self._core.action_chains.branches(agent_id, session_id)
        return ProviderResult({"items": [asdict(row) for row in rows]}, "NO_EFFECT")

    def history(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str,
        branch_id: str,
        room_id: str | None = None,
        before: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> ProviderResult:
        """使用十进制游标倒序读取有界节点页。"""
        session_room(self._core, project_id, agent_id, session_id, room_id)
        identifier(branch_id, "分支标识")
        if type(limit) is not int or not 1 <= limit <= PAGE_SIZE:
            raise CoreError("INVALID_ARGUMENT", "ActionChain 分页条数无效")
        rows = self._core.action_chains.history(
            agent_id,
            session_id,
            branch_id,
            before=history_before(before),
            limit=limit + 1,
        )
        items = [_node_data(row) for row in rows[:limit]]
        return ProviderResult(
            {
                "items": items,
                "next_cursor": items[-1]["sequence"] if len(rows) > limit else None,
            },
            "NO_EFFECT",
        )

    def node(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str,
        node_id: str,
        room_id: str | None = None,
    ) -> ProviderResult:
        """读取该会话内节点的执行引用和错误回执。"""
        session_room(self._core, project_id, agent_id, session_id, room_id)
        identifier(node_id, "节点标识")
        node = self._core.action_chains.node(agent_id, session_id, node_id)
        return ProviderResult(_node_data(node), "NO_EFFECT")

    def abilities(
        self, *, project_id: str, agent_id: str, cursor: dict | None = None
    ) -> ProviderResult:
        """用现有能力目录和授权读面展示该 Agent 的能力。"""
        identifier(project_id, "项目标识")
        identifier(agent_id, "Agent 标识")
        self._core.agents.project_agent(project_id, agent_id)
        page = self._abilities.catalog_list(cursor=cursor).value
        items = []
        for member in page["items"]:
            ref = ToolRef(member["package"], member["version"], member["member"])
            access = self._abilities.inspect(agent_id=agent_id, ref=asdict(ref)).value
            items.append({**member, **access})
        return ProviderResult({**page, "items": items}, "NO_EFFECT")

    def ability_write(
        self, action: str, /, *, project_id: str, agent_id: str, **arguments
    ) -> ProviderResult:
        """在确认项目归属后调用原有授权应用服务，保留效果回执。"""
        identifier(project_id, "项目标识")
        identifier(agent_id, "Agent 标识")
        self._core.agents.project_agent(project_id, agent_id)
        result = self._abilities.invoke(action, {**arguments, "agent_id": agent_id})
        return ProviderResult(
            {**result.value, "changed": result.reported_effect == "EFFECT_OCCURRED"},
            result.reported_effect,
        )


def _node_data(node: ActionNode) -> dict:
    return {**asdict(node), "sequence": str(node.sequence)}
