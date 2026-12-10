"""通过 Core 和 Init 实现 Project Agent 创建、详情及启停。"""

import asyncio
import json
import os
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress

from ghrah_core.project_runtime.manager_contract import MANAGER_ACTIONS, TURN_ADMISSION
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .agent_deletion import DELETE, AgentDeletions
from .agent_manager import AgentManager
from .agent_store import AgentStore
from .rooms import Rooms
from .storage import SubjectError, Write
from .validation import PAGE_SIZE, page, page_args, resource_id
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
SESSION_LIST = "project_agent_sessions"
SESSION_HISTORY = "project_agent_session_history"
SESSION_READS = (SESSION_LIST, SESSION_HISTORY)
BASE_BROWSER_ACTIONS = (*COLLECTION, *MEMBER, DELETE)
ACTIONS = (*BASE_BROWSER_ACTIONS, USAGE, *SESSION_READS, *MANAGER_ACTIONS, TURN_ADMISSION)
RUNTIME_PHASES = ("disabled", "ready", "failed", "unavailable", "starting", "stopping")
STATUS_SCAN_PAGES = 5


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
        rooms: Rooms,
        *,
        human_input_enabled: bool = False,
        lookup_endpoint: Callable[[str], Awaitable[dict | None]] | None = None,
    ) -> None:
        self._store, self._workspace, self._caller = store, workspace, caller
        self._target, self._control, self._rooms = target, control, rooms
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
        methods = (
            self.list,
            self.create,
            self.get,
            self._store.update,
            self._store.archive,
            self.configure,
            self.start,
            self.stop,
            self.usage,
            self.sessions,
            self.session_history,
        )
        return {
            **dict(zip((*COLLECTION, *MEMBER, USAGE, *SESSION_READS), methods, strict=True)),
            **self._manager.handlers(),
        }

    def deletions(self, db: sqlite3.Connection, workspaces: Workspaces) -> AgentDeletions:
        """复用 Core 与 Init 控制通道协调删除。"""
        return AgentDeletions(db, self._store, workspaces, self._core, self._control.request)

    async def _core(self, action: str, arguments: dict) -> dict:
        try:
            handle = await self._caller.open(self._target, actions=[action])
            try:
                result = await self._caller.call(handle, action, arguments)
            finally:
                await self._caller.close(handle)
        except RemoteError as exc:
            if exc.code == "SESSION_NOT_FOUND":
                raise SubjectError("NOT_FOUND", "Agent 的会话不存在") from exc
            if exc.code in ("BRANCH_NOT_FOUND", "NODE_NOT_FOUND"):
                raise SubjectError("NOT_FOUND", str(exc)) from exc
            if exc.code in {
                "INVALID_ARGUMENT",
                "NOT_FOUND",
                "AGENT_NOT_FOUND",
                "AGENT_BUSY",
                "AGENT_RETIRED",
                "ABILITY_UNAVAILABLE",
                "IDEMPOTENCY_CONFLICT",
                "AGENT_CONFIG_CONFLICT",
                "AGENT_EXECUTION_CONFLICT",
                "ACCESS_DENIED",
                "ABILITY_DENIED",
                "TOOL_UNAVAILABLE",
                "ABILITY_MEMBER_NOT_FOUND",
                "TOOL_NAME_CONFLICT",
                "INVALID_TOOL_NAME",
                "INVALID_TOOL_SELECTION",
                "SESSION_NAME_CONFLICT",
                "BRANCH_NAME_CONFLICT",
                "BRANCH_HEAD_CONFLICT",
                "BRANCH_CHANGED",
                "BRANCH_ARCHIVED",
                "BRANCH_DEFAULT",
                "BRANCH_FORK_UNAVAILABLE",
                "ACTION_CHAIN_ARCHIVE_UNAVAILABLE",
                "ACTION_CHAIN_CORRUPT",
                "BRANCH_CONFIGURATION_UNAVAILABLE",
                "CONTEXT_BUSY",
                "CONTEXT_CONFLICT",
                "STALE_AGENT_RUN",
                "STALE_DELIVERY",
                "TURN_NOT_FOUND",
                "TURN_NOT_PAUSED",
                "WAITING_HUMAN_INPUT",
                "MODEL_UNAVAILABLE",
            }:
                raise SubjectError(exc.code, str(exc)) from exc
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果未确认") from exc
        except OSError as exc:
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果未确认") from exc
        if not isinstance(result, dict):
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果格式无效")
        return result

    async def room_session(
        self, project_id: str, room_id: str, agent_id: str, session_id: str | None
    ) -> tuple[str, str]:
        """建立或核对 Core 会话，并取得已确认归属的主分支地址。"""
        scope = {"project_id": project_id, "room_id": room_id, "agent_id": agent_id}
        if session_id is not None:
            scope["session_id"] = session_id
        receipt = await self._core("project_room_session", scope)
        if any(receipt.get(key) != value for key, value in scope.items()):
            raise ProviderFault("CORE_UNAVAILABLE", "Core 会话回执归属不符")
        try:
            return resource_id(receipt.get("session_id")), resource_id(receipt.get("branch_id"))
        except SubjectError as exc:
            raise ProviderFault("CORE_UNAVAILABLE", "Core 会话回执无效") from exc

    async def create(
        self,
        principal: str,
        /,
        *,
        request_id: str,
        project_id: str,
        template_id: str,
        template_revision: int,
        name: str,
        description: str = "",
        abilities: Sequence[dict] | None = None,
    ) -> Write:
        """从指定模板修订创建或对账同一个 Agent。"""
        payload, existing = self._store.prepare(
            principal,
            request_id,
            project_id,
            template_id,
            template_revision,
            name,
            description,
            abilities,
        )
        if existing:
            return Write(self._store.get(project_id=project_id, agent_id=existing), False)
        try:
            receipt = await self._core("project_agent_create", payload)
        except ProviderFault as exc:
            raise ProviderFault("CREATION_PENDING", "创建结果待确认，请用同一请求重试") from exc
        if receipt.get("request_id") != payload["request_id"] or not isinstance(
            receipt.get("agent_id"), str
        ):
            raise ProviderFault("CREATION_PENDING", "创建回执待核对，请用同一请求重试")
        return self._store.finish(payload["request_id"], receipt["agent_id"])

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
            self._core("project_agent_get", {"project_id": project_id, "agent_id": agent_id}),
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
        return {
            **row,
            "core": core,
            "runtime": {
                **runtime,
                "busy": occupied > 0 if occupied is not None else None,
                "turn_id": turn,
                "executing_session_id": core.get("executing_session_id") if matching else None,
                "occupied_slots": occupied,
                "turn_slots": core.get("turn_slots") if matching else None,
                "wait_reason": (
                    core.get("wait_reason")
                    if matching or (core and core.get("wait_reason") == "agent_offline")
                    else None
                ),
                "active_turns": core.get("active_turns", []) if matching else [],
                "suspended_turns": core.get("suspended_turns", []) if core else [],
            },
            "workspace": self._workspace.get(project_id=project_id, agent_id=agent_id),
        }

    async def sessions(self, *, project_id: str, agent_id: str, cursor: str | None = None) -> dict:
        """列出已确认 Project 归属的会话，按持久绑定取得 Room 名称。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        result = await self._core(
            SESSION_LIST,
            {
                "project_id": project_id,
                "agent_id": agent_id,
                "cursor": cursor,
            },
        )
        items = []
        for item in result["items"]:
            session_id, room_id = item["session_id"], item["room_id"]
            room = self._rooms.agent_session_room(project_id, agent_id, session_id)
            if room_id == (room["room_id"] if room else None):
                items.append(
                    {
                        "session_id": session_id,
                        "name": room["name"] if room else item["name"],
                        "room": room,
                    }
                )
        return {"items": items, "next_cursor": result["next_cursor"]}

    async def session_history(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str,
        before: str | None = None,
        branch_id: str | None = None,
    ) -> dict:
        """按持久 Room 绑定转发展示会话或分支对话。"""
        return await self._manager.session_read(
            SESSION_HISTORY,
            project_id=project_id,
            agent_id=agent_id,
            session_id=session_id,
            before=before,
            **({"branch_id": branch_id} if branch_id is not None else {}),
        )

    async def usage(
        self, *, project_id: str, agent_id: str, window: str = "7d", room_id: str | None = None
    ) -> dict:
        """读回 Agent 用量，并按项目归属显示已有模型回执的 Room。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        if room_id is not None:
            self._rooms.get(project_id=project_id, room_id=room_id)
        usage = await self._core(
            USAGE,
            {"project_id": project_id, "agent_id": agent_id, "window": window, "room_id": room_id},
        )
        usage["rooms"] = [
            {"room_id": key, "name": self._rooms.get(project_id=project_id, room_id=key)["name"]}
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
    ) -> ProviderResult:
        """修改 Core 配置，保留项目展示修订。"""
        self._store.writable(project_id, agent_id)
        result = await self._core(
            "project_agent_configure",
            {
                "project_id": project_id,
                "agent_id": agent_id,
                "expected_revision": expected_revision,
                "model_endpoint": model_endpoint,
                "system_prompt": system_prompt,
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
