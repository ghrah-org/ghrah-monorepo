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
    BRANCH_TRANSCRIPT,
    BRANCH_UPDATE,
    CHAIN_BRANCHES,
    CHAIN_FORK,
    CHAIN_READS,
    CHAIN_TOPOLOGY,
    CHAIN_TURN,
    TURN_ADMISSION,
)
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .agent_manager_contract import (
    BRANCH_CREATE,
    EXECUTION_CONFIGURE,
    TURN_ABORT,
    TURN_ACTIONS,
    TURN_RESUME,
)
from .agent_store import AgentStore
from .bootstrap.room_queries import RoomQueries
from .entity.room_directory import RoomGetInputDTO
from .entity.room_history import TurnData, TurnStatus
from .legacy_handlers import unique_handlers
from .serialization import encode, project_fields
from .storage import SubjectError
from .validation import resource_id


class AgentManager:
    """先用 Subject 权威限定项目归属，再调用 Core。"""

    def __init__(
        self,
        store: AgentStore,
        rooms: RoomQueries,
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
        return unique_handlers(
            (
                "branch_read",
                (
                    (action, partial(self.branch_read, action))
                    for action in (*CHAIN_READS, BRANCH_CONFIGURATION, BRANCH_TRANSCRIPT)
                    if action not in (CHAIN_BRANCHES, CHAIN_TOPOLOGY)
                ),
            ),
            (
                "AgentManager",
                (
                    (CHAIN_BRANCHES, self.branches),
                    (CHAIN_TOPOLOGY, self.topology),
                    (BRANCH_DIRECTORY, self.directory),
                    (BRANCH_CREATE, self.create_branch),
                    (BRANCH_UPDATE, partial(self.branch_write, BRANCH_UPDATE)),
                    (EXECUTION_CONFIGURE, partial(self.agent_write, EXECUTION_CONFIGURE)),
                    (BRANCH_COMPACTION_STATUS, partial(self.branch_read, BRANCH_COMPACTION_STATUS)),
                    (TURN_ADMISSION, self.turn_admission),
                    (ABILITY_LIST, self.abilities),
                ),
            ),
            (
                "branch_write",
                (
                    (action, partial(self.branch_write, action))
                    for action in (BRANCH_COMPACT, CHAIN_FORK, BRANCH_CONFIGURE, *TURN_ACTIONS)
                ),
            ),
            (
                "agent_write",
                ((action, partial(self.agent_write, action)) for action in ABILITY_WRITES),
            ),
        )

    async def branches(
        self,
        *,
        project_id: str,
        agent_id: str,
        room_id: str | None = None,
        cursor: str | None = None,
        branch_id: str | None = None,
        order: str = "id",
    ) -> dict:
        """读取可见的分支目录。"""
        return await self.directory(
            project_id=project_id,
            agent_id=agent_id,
            room_id=room_id,
            cursor=cursor,
            branch_id=branch_id,
            order=order,
        )

    async def directory(
        self,
        *,
        project_id: str,
        agent_id: str,
        room_id: str | None = None,
        cursor: str | None = None,
        branch_id: str | None = None,
        order: str = "id",
        join_room_id: str | None = None,
    ) -> dict:
        """读取已授权的分支目录并附上 Room 成员状态。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        arguments = {"agent_id": agent_id, "cursor": cursor, "order": order}
        if branch_id is not None:
            arguments["branch_id"] = resource_id(branch_id)
        if join_room_id is not None:
            self._store.writable(project_id, agent_id)
            self._rooms.directory.get(RoomGetInputDTO(project_id, join_room_id))
            if room_id is not None or branch_id is not None:
                raise SubjectError("INVALID_ARGUMENT", "入会只使用一个 Room 范围")
            return await self._core(BRANCH_DIRECTORY, arguments)
        if room_id is not None:
            delivery = self._rooms.directory.delivery(project_id, agent_id, resource_id(room_id))
            if delivery is None:
                raise SubjectError("NOT_FOUND", "该 Agent 不是此 Room 的成员")
            result = await self._core(BRANCH_DIRECTORY, arguments)
            return {**result, "room_delivery": encode(delivery)}
        result = await self._core(BRANCH_DIRECTORY, arguments)
        return {
            **result,
            "room_deliveries": [
                encode(item) for item in self._rooms.directory.deliveries(project_id, agent_id)
            ],
        }

    async def topology(self, *, project_id: str, agent_id: str, branches: list) -> dict:
        """核对 Agent 项目归属，再按 Agent 与 Branch 读取拓扑。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        if not isinstance(branches, list) or not 1 <= len(branches) <= 6:
            raise SubjectError("INVALID_ARGUMENT", "请选择一至六条分支")
        for address in branches:
            if not isinstance(address, dict) or set(address) != {"branch_id"}:
                raise SubjectError("INVALID_ARGUMENT", "分支轨迹地址无效")
            resource_id(address["branch_id"])
        return await self._core(CHAIN_TOPOLOGY, {"agent_id": agent_id, "branches": branches})

    async def branch_read(
        self,
        action: str,
        /,
        *,
        project_id: str,
        agent_id: str,
        room_id: str | None = None,
        **arguments,
    ) -> dict:
        """核对 Project 和 Room 成员关系后读取指定分支。"""
        self._branch_scope(project_id, agent_id, room_id)
        scope = (
            {"project_id": project_id, "room_id": room_id}
            if (room_id is not None and action in (CHAIN_TURN, BRANCH_TRANSCRIPT))
            else {}
        )
        result = await self._core(action, {**arguments, **scope, "agent_id": agent_id})
        if action == BRANCH_CONFIGURATION and self._lookup_endpoint is not None:
            if endpoint := result.get("pending_configuration", result["configuration"])[
                "model_endpoint"
            ]:
                result["endpoint_profile"] = await self._lookup_endpoint(endpoint)
        return result

    def _branch_scope(
        self,
        project_id: str,
        agent_id: str,
        room_id: str | None,
        *,
        write: bool = False,
        require_active: bool = False,
    ) -> None:
        if write:
            self._store.writable(project_id, agent_id)
        else:
            self._store.get(project_id=project_id, agent_id=agent_id)
        if room_id is not None:
            room_id = resource_id(room_id)
            delivery = self._rooms.directory.delivery(project_id, agent_id, room_id)
            if delivery is None:
                raise SubjectError("NOT_FOUND", "该 Agent 不是此 Room 的成员")
            if write and delivery.archived:
                raise SubjectError("ROOM_ARCHIVED", "请先恢复已归档的 Room")
            if require_active and not delivery.active:
                raise SubjectError("ROOM_READ_ONLY", "该 Agent 已退出原 Room")

    async def create_branch(
        self,
        *,
        project_id: str,
        agent_id: str,
        name: str,
        request_id: str,
    ) -> ProviderResult:
        """核对写权限后，由 Core 从逻辑起点创建分支。"""
        self._store.writable(project_id, agent_id)
        result = await self._core(
            "agent_branch_create", {"agent_id": agent_id, "name": name, "request_id": request_id}
        )
        result.pop("agent_id", None)
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")

    async def branch_write(
        self,
        action: str,
        /,
        *,
        project_id: str,
        agent_id: str,
        room_id: str | None = None,
        **arguments,
    ) -> ProviderResult:
        """核对可写的 Agent 与 Room 后提交分支操作。"""
        self._branch_scope(
            project_id,
            agent_id,
            room_id,
            write=action != TURN_ABORT,
            require_active=action == TURN_RESUME,
        )
        if (
            action == BRANCH_UPDATE
            and arguments.get("archive") is True
            and any(
                room.default_branch_id == arguments.get("branch_id")
                for room in self._rooms.directory.deliveries(project_id, agent_id)
            )
        ):
            raise SubjectError("BRANCH_DEFAULT", "请先切换 Room 默认分支")
        control = TURN_ACTIONS.get(action)
        if control and room_id is not None and arguments.get("turn_id") is not None:
            self._rooms.origins.require_control(project_id, room_id, agent_id, arguments)
        result = await self._core(control or action, {**arguments, "agent_id": agent_id})
        if control:
            return self._control_result(project_id, agent_id, room_id, arguments, result)
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")

    def _control_result(
        self, project_id: str, agent_id: str, room_id: str | None, target: dict, result: dict
    ) -> ProviderResult:
        probe = target.get("turn_id") is None
        origin = self._rooms.origins.lookup(project_id, agent_id, result, room_id=room_id)
        if probe and (not result.get("turn_id") or (room_id is not None and origin is None)):
            return ProviderResult({"state": "idle", "changed": False}, "NO_EFFECT")
        if (
            result.get("branch_id") != target.get("branch_id")
            or result.get("agent_id") != agent_id
            or (
                not probe
                and (
                    result.get("turn_id") != target["turn_id"]
                    or result.get("delivery_id") != target.get("delivery_id")
                    or result.get("position") != 0
                    or (room_id is not None and origin is None)
                )
            )
        ):
            raise ProviderFault(
                "CORE_UNAVAILABLE",
                "控制回执与原投递不一致",
                effect="NO_EFFECT" if probe else "UNKNOWN",
            )
        try:
            status = encode(project_fields(TurnStatus if probe else TurnData, result))
        except (ValueError, TypeError) as exc:
            raise ProviderFault(
                "CORE_UNAVAILABLE", "无法核对轮次状态", effect="NO_EFFECT" if probe else "UNKNOWN"
            ) from exc
        changed = not probe and result["changed"]
        return ProviderResult(
            {**status, "room_id": origin, "changed": changed},
            "EFFECT_OCCURRED" if changed else "NO_EFFECT",
        )

    def turn_admission(
        self, *, project_id: str, agent_id: str, branch_id: str, room_id: str | None
    ) -> dict:
        """供 Core 在继续原分支前重新核对当前成员归属。"""
        resource_id(branch_id)
        self._branch_scope(project_id, agent_id, room_id, write=True, require_active=True)
        return {"admitted": True, "human_input": room_id is not None and self._human_input_enabled}

    async def abilities(
        self, *, project_id: str, agent_id: str, cursor: dict | None = None
    ) -> dict:
        """读取项目内 Agent 的能力、授权和工具绑定。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        return await self._core(ABILITY_LIST, {"agent_id": agent_id, "cursor": cursor})

    async def agent_write(
        self, action: str, /, *, project_id: str, agent_id: str, **arguments
    ) -> ProviderResult:
        """在可写项目与 Agent 上转发现有 Core 管理动作。"""
        self._store.writable(project_id, agent_id)
        core_action = "agent_execution_configure" if action == EXECUTION_CONFIGURE else action
        result = await self._core(core_action, {**arguments, "agent_id": agent_id})
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")
