"""在 Project 授权边界转交受管 Agent 的定向消息。"""

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

from .agent_access import ProjectAgentAccess
from .agent_store import AgentStore
from .message_port import call_message_port
from .validation import resource_id

SEND = "message_send"
GET = "message_get"
ACTIONS = (SEND, GET)
CORE_SEND = "project_agent_message_send"
CORE_GET = "project_agent_message_get"


class AgentMessages:
    """从调用进程域核定发件人，并限定收件人属于同一个 Project。"""

    def __init__(
        self, caller: KernelClient, path: str, access: ProjectAgentAccess, agents: AgentStore
    ) -> None:
        self._caller, self._path, self._access, self._agents = caller, path, access, agents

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
                **sender,
                "target_agent_id": target_agent_id,
                "branch_id": resource_id(branch_id),
                "request_id": request_id,
                "text": text,
                "kind": kind,
                "allow_new": not target["archived"],
            },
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
            {**sender, "message_id": resource_id(message_id)},
        )
