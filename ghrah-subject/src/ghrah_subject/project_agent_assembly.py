"""通过 Core Scheme 直接装配 Project Agent 的能力成员。"""

from collections.abc import Awaitable, Callable, Sequence

from ghrah_kernel.provider import ProviderFault

from .agent_store import AgentStore
from .storage import Write

ASSEMBLY_CREATE = "project_agent_assembly_create"
MEMBERS = "project_agent_members"
ASSEMBLY_ACTIONS = (ASSEMBLY_CREATE, MEMBERS)
CoreCaller = Callable[[str, dict], Awaitable[dict]]


class ProjectAgentAssembly:
    """代理 Core 的装配创建与成员状态，不在 Subject 保存成员副本。"""

    def __init__(self, store: AgentStore, core: CoreCaller) -> None:
        self._store, self._core = store, core

    def handlers(self) -> dict:
        """返回直接装配的固定动作表。"""
        return {ASSEMBLY_CREATE: self.assembly_create, MEMBERS: self.members}

    async def assembly_create(
        self,
        principal: str,
        /,
        *,
        request_id: str,
        project_id: str,
        name: str,
        members: Sequence[dict],
        description: str = "",
    ) -> Write:
        """登记项目归属后经 Core Scheme 创建并原子装配能力成员。"""
        payload, existing = self._store.prepare_assembly(
            principal, request_id, project_id, name, description, members
        )
        if existing is not None:
            return Write(self._store.get(project_id=project_id, agent_id=existing), False)
        try:
            receipt = await self._core("agent_assembly_create", payload)
        except ProviderFault as exc:
            raise ProviderFault(
                "CREATION_PENDING", "Core 装配结果未确认，请使用相同请求编号重试"
            ) from exc
        if receipt.get("request_id") != payload["request_id"] or not isinstance(
            receipt.get("agent_id"), str
        ):
            raise ProviderFault(
                "CREATION_PENDING", "Core 装配回执与请求不一致，请使用相同请求编号重试"
            )
        return self._store.finish(payload["request_id"], receipt["agent_id"])

    async def members(self, *, project_id: str, agent_id: str) -> dict:
        """核对 Project 归属后经 Core Scheme 读取当前成员及其可用、授权和绑定状态。"""
        self._store.get(project_id=project_id, agent_id=agent_id)
        receipt = await self._core("agent_members", {"agent_id": agent_id})
        if receipt.get("agent_id") != agent_id or not isinstance(receipt.get("members"), list):
            raise ProviderFault("CORE_UNAVAILABLE", "Core 成员状态回执无效")
        return receipt
