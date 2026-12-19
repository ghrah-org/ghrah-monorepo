"""通过 Core 和 Init 实现 Project Agent 详情及启停。"""

import asyncio
import json
import os
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import fields

from ghrah_core.project_runtime.manager_contract import (
    BRANCH_DIRECTORY,
    BRANCH_TRANSCRIPT,
    TURN_ADMISSION,
)
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .adapters.kernel.agent_management import KernelAgentManagement
from .agent_deletion import DELETE, AgentDeletions
from .agent_manager import AgentManager
from .agent_manager_contract import BRANCH_CREATE, MANAGER_ACTIONS
from .agent_store import AgentStore
from .bootstrap.room_queries import RoomQueries
from .entity.room_directory import RoomGetInputDTO
from .entity.room_history import TurnStatus
from .legacy_handlers import unique_handlers
from .storage import SubjectError
from .validation import PAGE_SIZE, page, page_args
from .workspace_runs import WorkspaceRuns
from .workspaces import Workspaces

COLLECTION = ("project_agent_list", "project_agent_create")
MEMBER = (
    "project_agent_get",
    "project_agent_update",
    "project_agent_archive",
    "project_agent_configure",
    "project_agent_start",
    "project_agent_stop",
)
USAGE = "project_agent_usage"
BASE_BROWSER_ACTIONS = (*COLLECTION, *MEMBER, DELETE)
ACTIONS = (
    *BASE_BROWSER_ACTIONS,
    USAGE,
    *MANAGER_ACTIONS,
    BRANCH_CREATE,
    BRANCH_DIRECTORY,
    BRANCH_TRANSCRIPT,
    TURN_ADMISSION,
)
RUNTIME_PHASES = ("disabled", "ready", "failed", "unavailable", "starting", "stopping")
STATUS_SCAN_PAGES = 5
_STATUS_FIELDS = frozenset(field.name for field in fields(TurnStatus))


class AgentControl:
    """受信 Subject 向当前 Init 发送精确实例管理请求。"""

    def __init__(self, config: dict) -> None:
        self._path = config["path"]
        self._token = config["token"]

    async def request(self, action: str, project_id: str, agent_id: str) -> dict:
        """读取实际启动、停止或状态的管理回执。"""
        return await self._request(action, project_id, agent_id=agent_id)

    async def statuses(self, project_id: str, agent_ids: list[str]) -> dict:
        """向 Init 一次读取一页已确认归属的 Agent 摘要。"""
        return await self._request("statuses", project_id, agent_ids=agent_ids)

    async def _request(self, action: str, project_id: str, **scope: str | list[str]) -> dict:
        data = json.dumps(
            {"action": action, "project_id": project_id, "token": self._token, **scope}
        )
        payload = data.encode() + b"\n"
        try:
            async with asyncio.timeout(10):
                reply = json.loads(await self._exchange(payload))
                if not isinstance(reply, dict):
                    raise ValueError("Init 管理回执须为对象")
        except (ValueError, OSError, EOFError) as exc:
            raise ProviderFault("AGENT_CONTROL_UNAVAILABLE", "Init 管理结果未确认") from exc
        if not reply.get("ok"):
            raise ProviderFault("AGENT_CONTROL_FAILED", reply["error"])
        return reply["result"]

    async def _exchange(self, payload: bytes) -> bytes:
        if os.name == "nt":
            from ghrah_kernel.windows_pipe import request_line

            return await asyncio.to_thread(request_line, self._path, payload, timeout=8000)
        reader, writer = await asyncio.open_unix_connection(self._path)
        try:
            writer.write(payload)
            await writer.drain()
            return await reader.readline()
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()


class ProjectAgents:
    """Subject 本地归属与 Core 和 Init 的受信协调。"""

    def __init__(
        self,
        store: AgentStore,
        workspace: WorkspaceRuns,
        caller: KernelClient,
        target: str,
        control: AgentControl,
        rooms: RoomQueries,
        *,
        human_input_enabled: bool = False,
        lookup_endpoint: Callable[[str], Awaitable[dict | None]] | None = None,
    ) -> None:
        self._store, self._workspace = store, workspace
        self._core = KernelAgentManagement(caller, target).call
        self._control, self._rooms = control, rooms
        self._lookup_endpoint = lookup_endpoint
        self._manager = AgentManager(
            store,
            rooms,
            self._core,
            human_input_enabled=human_input_enabled,
            lookup_endpoint=lookup_endpoint,
        )

    def handlers(self) -> dict:
        """返回 Project Scheme 的固定动作表。"""
        return unique_handlers(
            (
                "ProjectAgents",
                (
                    ("project_agent_list", self.list),
                    ("project_agent_get", self.get),
                    ("project_agent_update", self._store.update),
                    ("project_agent_archive", self._store.archive),
                    ("project_agent_configure", self.configure),
                    ("project_agent_start", self.start),
                    ("project_agent_stop", self.stop),
                    (USAGE, self.usage),
                ),
            ),
            ("AgentManager", self._manager.handlers().items()),
        )

    def deletions(self, db: sqlite3.Connection, workspaces: Workspaces) -> AgentDeletions:
        """复用 Core 与 Init 控制通道协调删除。"""
        return AgentDeletions(db, self._store, workspaces, self._core, self._control.request)

    async def list(
        self,
        *,
        project_id: str,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
        include_archived: bool = False,
        include_runtime: bool = False,
        archive_state: str | None = None,
        query: str = "",
        phase: str | None = None,
    ) -> dict:
        """分页读取搜索结果，按需附带或筛选 Init 的状态摘要。"""
        page_args(cursor, limit, include_archived)
        if type(include_runtime) is not bool or (phase is not None and phase not in RUNTIME_PHASES):
            raise SubjectError("INVALID_ARGUMENT", "运行状态筛选参数无效")
        filters = dict(
            project_id=project_id,
            query=query,
            include_archived=include_archived,
            archive_state=archive_state,
        )
        if phase is None:
            result = self._store.list(cursor=cursor, limit=limit, **filters)
            if include_runtime:
                await self._add_statuses(project_id, result["items"])
            return result

        matches = []
        available = True
        for _ in range(STATUS_SCAN_PAGES):
            batch = self._store.list(cursor=cursor, **filters)
            available = await self._add_statuses(project_id, batch["items"], available=available)
            matches.extend(row for row in batch["items"] if row["runtime"]["phase"] == phase)
            cursor = batch["next_cursor"]
            if cursor is None or len(matches) > limit:
                break
        result = page(matches, limit, "agent_id")
        # 扫描到本次预算时，从最后一条已检查的候选继续。
        if result["next_cursor"] is None:
            result["next_cursor"] = cursor
        return result

    async def _add_statuses(
        self, project_id: str, rows: list[dict], *, available: bool = True
    ) -> bool:
        statuses = {}
        if rows and available:
            try:
                statuses = await self._control.statuses(
                    project_id, [row["agent_id"] for row in rows]
                )
            except ProviderFault:
                available = False
        for row in rows:
            row["runtime"] = statuses.get(row["agent_id"], {"phase": "unavailable"})
        return available

    async def get(self, *, project_id: str, agent_id: str) -> dict:
        """聚合项目记录、Core 配置、实际进程状态及 Workspace。"""
        row = self._store.get(project_id=project_id, agent_id=agent_id)
        core, runtime = await asyncio.gather(
            self._core("agent_get", {"agent_id": agent_id}),
            self._control.request("status", project_id, agent_id),
            return_exceptions=True,
        )
        core = core if isinstance(core, dict) else None
        if self._lookup_endpoint is not None and core is not None and core.get("model_endpoint"):
            core["endpoint_profile"] = await self._lookup_endpoint(core["model_endpoint"])
        runtime = runtime if isinstance(runtime, dict) else {"phase": "unavailable"}
        matching = (
            core is not None
            and "turn_id" in core
            and runtime.get("phase") in ("ready", "disabled")
            and core["instance_id"] == runtime.get("instance_id")
        )
        turn = core["turn_id"] if matching else None
        occupied = core.get("occupied_slots", int(turn is not None)) if matching else None

        def runtime_turns(key: str, visible: bool = True) -> list[dict]:
            if core is None or key not in core:
                return []
            statuses = []
            items = []
            for current in core[key]:
                status = {k: v for k, v in current.items() if k in _STATUS_FIELDS}
                statuses.append(status)
                if visible and current.get("turn_id") is not None:
                    room = self._rooms.origins.lookup(project_id, agent_id, current)
                    items.append({**status, "room_id": room})
            core[key] = statuses
            return items

        active = runtime_turns("active_turns", matching)
        suspended = runtime_turns("suspended_turns")
        return {
            **row,
            "core": core,
            "runtime": {
                **runtime,
                "busy": occupied > 0 if occupied is not None else None,
                "turn_id": turn,
                "executing_branch_id": core.get("executing_branch_id") if matching else None,
                "occupied_slots": occupied,
                "turn_slots": core.get("turn_slots") if matching else None,
                "wait_reason": (
                    core.get("wait_reason")
                    if matching or (core and core.get("wait_reason") == "agent_offline")
                    else None
                ),
                "active_turns": active,
                "suspended_turns": suspended,
            },
            "workspace": self._workspace.get(project_id=project_id, agent_id=agent_id),
        }

    async def usage(
        self, *, project_id: str, agent_id: str, window: str = "7d", room_id: str | None = None
    ) -> dict:
        """读回 Agent 用量，并按项目归属显示已有模型回执的 Room。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        if room_id is not None:
            self._rooms.directory.get(RoomGetInputDTO(project_id, room_id))
        usage = await self._core(
            USAGE,
            {"agent_id": agent_id, "window": window, "room_id": room_id},
        )
        usage["rooms"] = [
            {
                "room_id": key,
                "name": self._rooms.directory.get(RoomGetInputDTO(project_id, key)).name,
            }
            for key in usage["rooms"]
        ]
        return usage

    async def configure(
        self,
        *,
        project_id: str,
        agent_id: str,
        expected_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
        model_options: dict | None = None,
        max_iterations: int | None = None,
        communication_timeout: float | None = None,
    ) -> ProviderResult:
        """修改 Core 配置，保留项目展示修订。"""
        self._store.writable(project_id, agent_id)
        result = await self._core(
            "agent_configure",
            {
                "agent_id": agent_id,
                "expected_revision": expected_revision,
                "model_endpoint": model_endpoint,
                "system_prompt": system_prompt,
                "max_iterations": max_iterations,
                "communication_timeout": communication_timeout,
                **({"model_options": model_options} if model_options is not None else {}),
            },
        )
        return ProviderResult(result, "EFFECT_OCCURRED")

    async def start(self, *, project_id: str, agent_id: str) -> ProviderResult:
        """经 Init 启动受管实例。"""
        self._store.writable(project_id, agent_id)
        result = await self._control.request("start", project_id, agent_id)
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")

    async def stop(self, *, project_id: str, agent_id: str) -> ProviderResult:
        """经 Init 停止受管实例，归档记录也可以停止。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        result = await self._control.request("stop", project_id, agent_id)
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")
