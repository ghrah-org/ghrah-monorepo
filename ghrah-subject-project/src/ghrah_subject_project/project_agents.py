"""通过 Core 和 Init 实现 Project Agent 创建、详情及启停。"""

import asyncio
import json
from contextlib import suppress

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .agent_store import AgentStore
from .storage import SubjectError, Write
from .validation import resource_id
from .workspace_runs import WorkspaceRuns

COLLECTION = ("project_agent_list", "project_agent_create")
MEMBER = (
    "project_agent_get",
    "project_agent_update",
    "project_agent_archive",
    "project_agent_configure",
    "project_agent_start",
    "project_agent_stop",
)
ACTIONS = (*COLLECTION, *MEMBER)


class AgentControl:
    """受信 Subject 向当前 Init 发送精确实例管理请求。"""

    def __init__(self, config: dict) -> None:
        self._path = config["path"]
        self._token = config["token"]

    async def request(self, action: str, project_id: str, agent_id: str) -> dict:
        """读取实际启动、停止或状态的管理回执。"""
        try:
            async with asyncio.timeout(10):
                reader, writer = await asyncio.open_unix_connection(self._path)
                try:
                    writer.write(
                        json.dumps(
                            {
                                "action": action,
                                "project_id": project_id,
                                "agent_id": agent_id,
                                "token": self._token,
                            }
                        ).encode()
                        + b"\n"
                    )
                    await writer.drain()
                    reply = json.loads(await reader.readline())
                finally:
                    writer.close()
                    with suppress(OSError):
                        await writer.wait_closed()
        except (ValueError, OSError, TimeoutError) as exc:
            raise ProviderFault("AGENT_CONTROL_UNAVAILABLE", "Init 管理结果未确认") from exc
        if not reply.get("ok"):
            raise ProviderFault("AGENT_CONTROL_FAILED", reply["error"])
        return reply["result"]


class ProjectAgents:
    """Subject 本地归属与 Core 和 Init 的受信协调。"""

    def __init__(
        self,
        store: AgentStore,
        workspace: WorkspaceRuns,
        caller: KernelClient,
        target: str,
        control: AgentControl,
    ) -> None:
        self._store, self._workspace, self._caller = store, workspace, caller
        self._target, self._control = target, control

    def handlers(self) -> dict:
        """返回 Project Scheme 的固定动作表。"""
        methods = (
            self._store.list,
            self.create,
            self.get,
            self._store.update,
            self._store.archive,
            self.configure,
            self.start,
            self.stop,
        )
        return dict(zip(ACTIONS, methods, strict=True))

    async def _core(self, action: str, arguments: dict) -> dict:
        try:
            handle = await self._caller.open(self._target, actions=[action])
            try:
                result = await self._caller.call(handle, action, arguments)
            finally:
                await self._caller.close(handle)
        except RemoteError as exc:
            if exc.code in {
                "INVALID_ARGUMENT",
                "NOT_FOUND",
                "AGENT_NOT_FOUND",
                "ABILITY_UNAVAILABLE",
                "IDEMPOTENCY_CONFLICT",
                "AGENT_CONFIG_CONFLICT",
            }:
                raise SubjectError(exc.code, str(exc)) from exc
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果未确认") from exc
        except OSError as exc:
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果未确认") from exc
        if not isinstance(result, dict):
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果格式无效")
        return result

    async def room_session(self, project_id: str, room_id: str, agent_id: str) -> str:
        """建立并验证属于指定 Room 和 Agent 的 Core 会话回执。"""
        scope = {"project_id": project_id, "room_id": room_id, "agent_id": agent_id}
        receipt = await self._core("project_room_session", scope)
        if any(receipt.get(key) != value for key, value in scope.items()):
            raise ProviderFault("CORE_UNAVAILABLE", "Core 会话回执归属不符")
        try:
            return resource_id(receipt.get("session_id"))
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
        abilities: list,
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

    async def get(self, *, project_id: str, agent_id: str) -> dict:
        """聚合项目记录、Core 配置、实际进程状态及 Workspace。"""
        row = self._store.get(project_id=project_id, agent_id=agent_id)
        core, runtime = await asyncio.gather(
            self._core("project_agent_get", {"project_id": project_id, "agent_id": agent_id}),
            self._control.request("status", project_id, agent_id),
            return_exceptions=True,
        )
        return {
            **row,
            "core": core if isinstance(core, dict) else None,
            "runtime": runtime if isinstance(runtime, dict) else {"phase": "unavailable"},
            "workspace": self._workspace.get(project_id=project_id, agent_id=agent_id),
        }

    async def configure(
        self,
        *,
        project_id: str,
        agent_id: str,
        expected_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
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
