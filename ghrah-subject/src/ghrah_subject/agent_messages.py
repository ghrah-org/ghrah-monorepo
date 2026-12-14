"""在 Project 授权边界转交受管 Agent 的定向消息。"""

from ghrah_core.project_runtime.contracts import (
    CORE_GET,
    CORE_MANAGED_SEND,
    CORE_SEND,
    MANAGED_SEND,
)
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

from .agent_access import ProjectAgentAccess
from .agent_store import AgentStore
from .message_port import call_message_port
from .rooms import Rooms
from .storage import SubjectError
from .validation import resource_id

SEND = "message_send"
GET = "message_get"
ACTIONS = (SEND, GET, MANAGED_SEND)
CORE_PRINCIPAL = Subject("ghrah", "core-abilities", "service").ref


class AgentMessages:
    """从调用进程域核定发件人，并限定收件人属于同一个 Project。"""

    def __init__(
        self,
        caller: KernelClient,
        path: str,
        access: ProjectAgentAccess,
        agents: AgentStore,
        rooms: Rooms,
    ) -> None:
        self._caller, self._path, self._access, self._agents = caller, path, access, agents
        self._rooms = rooms

    async def send(
        self,
        context: ProviderContext,
        /,
        *,
        project_id: str,
        target_agent_id: str,
        branch_id: str,
        request_id: str,
        text: str,
        kind: str = "request",
    ) -> ProviderResult:
        """按明确的 Agent 与 Branch 地址投递纯文本。"""
        sender = self._access.resolve(project_id, {"caller_domain_id": context.caller_domain_id})
        target = self._agents.get(project_id=project_id, agent_id=target_agent_id)
        return await call_message_port(
            self._caller,
            context,
            self._path,
            CORE_SEND,
            {
                "agent_id": sender["agent_id"],
                "instance_id": sender["instance_id"],
                "target_agent_id": target_agent_id,
                "branch_id": resource_id(branch_id),
                "request_id": request_id,
                "text": text,
                "kind": kind,
                "allow_new": not target["archived"] and not target.get("deletion_state"),
            },
        )

    async def send_managed(
        self, context: ProviderContext, /, *, address: dict, arguments: dict
    ) -> ProviderResult:
        """持有 Subject 准入锁核对发件分支的 Room 准入和收件人，再由 Core 原子验权提交。"""
        if context.principal != CORE_PRINCIPAL:
            raise SubjectError("ACCESS_DENIED", "受管消息入口仅供 Core 使用")
        if not isinstance(address, dict) or not isinstance(arguments, dict):
            raise SubjectError("INVALID_ARGUMENT", "受管定向消息格式无效")
        sender = resource_id(address.get("agent_id"))
        resource_id(address.get("branch_id"))
        room_id = address.get("room_id")
        target = resource_id(arguments.get("target_agent_id"))
        resource_id(arguments.get("branch_id"))
        instance = self._access.for_instance(sender, resource_id(address.get("instance_id")))
        project_id = instance.project_id
        self._agents.writable(project_id, target)
        if room_id is not None:
            room = self._rooms.agent_room_delivery(project_id, sender, resource_id(room_id))
            if room is None or room["archived"] or not room["active"]:
                raise SubjectError("ROOM_READ_ONLY", "发件 Room 已归档或移除该 Agent")
        return await call_message_port(
            self._caller,
            context,
            self._path,
            CORE_MANAGED_SEND,
            {"address": address, "arguments": arguments},
        )

    async def get(
        self, context: ProviderContext, /, *, project_id: str, message_id: str
    ) -> ProviderResult:
        """读回当前调用 Agent 自己发出的消息。"""
        sender = self._access.resolve(project_id, {"caller_domain_id": context.caller_domain_id})
        return await call_message_port(
            self._caller,
            context,
            self._path,
            CORE_GET,
            {
                "agent_id": sender["agent_id"],
                "instance_id": sender["instance_id"],
                "message_id": resource_id(message_id),
            },
        )
