"""Subject 的 AgentManager 项目授权与 Core 转发。"""

from collections.abc import Awaitable, Callable
from functools import partial

from ghrah_core.project_runtime.manager_contract import (
    ABILITY_LIST,
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
    BRANCH_DIRECTORY,
    BRANCH_UPDATE,
    CHAIN_BRANCHES,
    CHAIN_FORK,
    CHAIN_READS,
    CONTEXT_COMPACT,
    CONTEXT_CREATE,
    CONTEXT_STATUS,
    EXECUTION_CONFIGURE,
    TURN_ABORT,
    TURN_ACTIONS,
    TURN_ADMISSION,
    TURN_RESUME,
)
from ghrah_kernel.provider import ProviderResult

from .agent_store import AgentStore
from .rooms import Rooms
from .storage import SubjectError
from .validation import resource_id


class AgentManager:
    """先用 Subject 权威限定项目归属，再调用 Core。"""

    def __init__(
        self,
        store: AgentStore,
        rooms: Rooms,
        core: Callable[[str, dict], Awaitable[dict]],
        *,
        human_input_enabled: bool = False,
        lookup_endpoint: Callable[[str], Awaitable[dict | None]] | None = None,
    ) -> None:
        self._store, self._rooms, self._core = store, rooms, core
        self._human_input_enabled = human_input_enabled
        self._lookup_endpoint = lookup_endpoint

    def handlers(self) -> dict:
        """返回 AgentManager 专用的链读取和能力动作。"""
        return {
            **{
                action: partial(self.session_read, action)
                for action in (*CHAIN_READS, BRANCH_CONFIGURATION)
                if action != CHAIN_BRANCHES
            },
            CHAIN_BRANCHES: self.branches,
            BRANCH_UPDATE: partial(self.session_write, BRANCH_UPDATE),
            CONTEXT_CREATE: partial(self.agent_write, CONTEXT_CREATE),
            EXECUTION_CONFIGURE: partial(self.agent_write, EXECUTION_CONFIGURE),
            CONTEXT_STATUS: partial(self.session_read, CONTEXT_STATUS),
            BRANCH_COMPACTION_STATUS: partial(self.session_read, BRANCH_COMPACTION_STATUS),
            TURN_ADMISSION: self.turn_admission,
            **{
                action: partial(self.session_write, action)
                for action in (
                    CONTEXT_COMPACT,
                    BRANCH_COMPACT,
                    CHAIN_FORK,
                    BRANCH_CONFIGURE,
                    *TURN_ACTIONS,
                )
            },
            ABILITY_LIST: self.abilities,
            **{action: partial(self.agent_write, action) for action in ABILITY_WRITES},
        }

    async def branches(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        cursor: str | None = None,
    ) -> dict:
        """按 Room 查询可用分支，并兼容原 Agent 管理页的目录。"""
        if room_id is not None:
            if session_id is not None:
                raise SubjectError("INVALID_ARGUMENT", "请选择一种分支目录作用域")
            self._store.get(project_id=project_id, agent_id=agent_id)
            room_id = resource_id(room_id)
            delivery = self._rooms.agent_room_delivery(project_id, agent_id, room_id)
            if delivery is None:
                raise SubjectError("NOT_FOUND", "该 Agent 不是此 Room 的成员")
            result = await self._core(
                BRANCH_DIRECTORY,
                {
                    "project_id": project_id,
                    "agent_id": agent_id,
                    "room_id": room_id,
                    "cursor": cursor,
                },
            )
            return {**result, "room_delivery": delivery}
        if session_id is not None:
            return await self.session_read(
                CHAIN_BRANCHES,
                project_id=project_id,
                agent_id=agent_id,
                session_id=session_id,
                cursor=cursor,
            )
        self._store.get(project_id=project_id, agent_id=agent_id)
        result = await self._core(
            CHAIN_BRANCHES, {"project_id": project_id, "agent_id": agent_id, "cursor": cursor}
        )
        rooms = {
            session: self._rooms.agent_session_room(
                project_id, agent_id, session, include_delivery=True
            )
            for session in dict.fromkeys(row["session_id"] for row in result["items"])
        }
        return {
            **result,
            "items": [
                {**row, "room_delivery": rooms[row["session_id"]]} for row in result["items"]
            ],
        }

    async def session_read(
        self, action: str, /, *, project_id: str, agent_id: str, session_id: str, **arguments
    ) -> dict:
        """复用持久 Room 绑定转发 Session 和 ActionChain 的只读动作。"""
        scope = self._session_scope(project_id, agent_id, session_id, arguments)
        result = await self._core(action, {**arguments, **scope})
        if action == BRANCH_CONFIGURATION and self._lookup_endpoint is not None:
            if endpoint := result["configuration"]["model_endpoint"]:
                result["endpoint_profile"] = await self._lookup_endpoint(endpoint)
        if action == CHAIN_BRANCHES and scope["room_id"]:
            room = self._rooms.agent_session_room(
                project_id, agent_id, session_id, include_delivery=True
            )
            if room is not None:
                return {**result, "room_delivery": room}
        return result

    def _session_scope(
        self,
        project_id: str,
        agent_id: str,
        session_id: str,
        arguments: dict,
        *,
        write: bool = False,
    ) -> dict:
        if "room_id" in arguments:
            raise SubjectError("INVALID_ARGUMENT", "会话 Room 归属由服务端核定")
        self._store.get(project_id=project_id, agent_id=agent_id)
        room = self._rooms.agent_session_room(project_id, agent_id, resource_id(session_id))
        if write and room and room["archived"]:
            raise SubjectError("ROOM_ARCHIVED", "请先恢复已归档的 Room")
        return {
            "project_id": project_id,
            "agent_id": agent_id,
            "session_id": session_id,
            "room_id": room["room_id"] if room else None,
        }

    async def session_write(
        self, action: str, /, *, project_id: str, agent_id: str, session_id: str, **arguments
    ) -> ProviderResult:
        """校验可写的 Agent 和 Room 后写入指定会话。"""
        if action in (TURN_RESUME, BRANCH_COMPACT):
            if "room_id" in arguments:
                raise SubjectError("INVALID_ARGUMENT", "轮次 Room 归属由服务端核定")
            scope = self._turn_scope(project_id, agent_id, session_id)
        else:
            if action != TURN_ABORT:
                self._store.writable(project_id, agent_id)
            scope = self._session_scope(
                project_id, agent_id, session_id, arguments, write=action != TURN_ABORT
            )
        if action == BRANCH_UPDATE:
            room = self._rooms.agent_session_room(
                project_id, agent_id, session_id, include_delivery=True
            )
            arguments["default_branch_id"] = room["default_branch_id"] if room else None
        result = await self._core(action, {**arguments, **scope})
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")

    def _turn_scope(self, project_id: str, agent_id: str, session_id: str) -> dict:
        self._store.writable(project_id, agent_id)
        scope = self._session_scope(project_id, agent_id, session_id, {}, write=True)
        if (
            scope["room_id"]
            and self._rooms.agent_session_room(project_id, agent_id, session_id, active=True)
            is None
        ):
            raise SubjectError("ROOM_READ_ONLY", "该 Agent 已退出原 Room，无法继续该轮次")
        return scope

    def turn_admission(
        self, *, project_id: str, agent_id: str, session_id: str, room_id: str | None
    ) -> dict:
        """供 Core 在恢复已预约的轮次前重新核对当前归属。"""
        scope = self._turn_scope(project_id, agent_id, session_id)
        if scope["room_id"] != room_id:
            raise SubjectError("ROOM_READ_ONLY", "该轮次的原 Room 已失效")
        return {"admitted": True, "human_input": room_id is not None and self._human_input_enabled}

    async def abilities(
        self, *, project_id: str, agent_id: str, cursor: dict | None = None
    ) -> dict:
        """读取项目内 Agent 的能力、授权和工具绑定。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        return await self._core(
            ABILITY_LIST, {"project_id": project_id, "agent_id": agent_id, "cursor": cursor}
        )

    async def agent_write(
        self, action: str, /, *, project_id: str, agent_id: str, **arguments
    ) -> ProviderResult:
        """在可写项目与 Agent 上转发现有 Core 管理动作。"""
        self._store.writable(project_id, agent_id)
        result = await self._core(
            action, {**arguments, "project_id": project_id, "agent_id": agent_id}
        )
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")
