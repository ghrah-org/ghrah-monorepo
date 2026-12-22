"""连接 Agent 目录、能力库与原有授权和绑定事务。"""

from dataclasses import asdict

from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.core import Core


class AbilityAccessAdapter:
    """为管理服务提供同一 Core 实例的授权事实与原子写入入口。"""

    def __init__(self, core: Core, library: AbilityLibrary) -> None:
        self._agents = core.agents
        self._access = core.abilities
        self._library = library

    def agents(self) -> list[tuple[str, str]]:
        """只读取列表所需的身份和名称。"""
        return [(agent.agent_id, agent.name) for agent in self._agents.list()]

    def state(self, ref: ToolRef) -> dict | None:
        """读取精确版本的装配和可用性。"""
        state = self._library.state(ref)
        return asdict(state) if state is not None else None

    def explain(self, agent_id: str, ref: ToolRef) -> dict:
        """返回授权决定和有效绑定。"""
        return {
            **asdict(self._access.explain(agent_id, ref)),
            "bindings": list(self._access.bindings(agent_id, ref)),
        }

    def grant(self, agent_id: str, ref: ToolRef) -> bool:
        """在原授权事务中授予成员。"""
        return self._access.grant(agent_id, ref)

    def revoke(self, agent_id: str, ref: ToolRef) -> bool:
        """在原授权事务中撤销成员与别名。"""
        return self._access.revoke(agent_id, ref)

    def default_names(self, agent_id: str, ref: ToolRef) -> set[str]:
        """读取指定成员的默认别名。"""
        return {
            binding.name
            for binding in self._access.authorized_tools(agent_id, defaults_only=True)
            if binding.ref == ref
        }

    def bind(self, agent_id: str, name: str, ref: ToolRef) -> dict:
        """返回写入或复用的绑定身份。"""
        bound = self._access.bind(agent_id, name, ref)
        return {"binding_id": bound.binding_id, "name": bound.name}

    def unbind(self, agent_id: str, name: str) -> bool:
        """解除指定别名。"""
        return self._access.unbind(agent_id, name)

    def binding_snapshot(self, agent_id: str) -> dict:
        """读取版本和默认绑定列表。"""
        return self._access.binding_snapshot(agent_id)

    def replace_bindings(
        self, agent_id: str, expected_version: str, bindings: tuple[tuple[str, ToolRef], ...]
    ) -> tuple[dict, bool]:
        """保留目录对预期版本的检查和整批回滚。"""
        return self._access.replace_bindings(agent_id, expected_version, bindings)

    def configure_host(
        self, principal: str, contract: str, enabled: bool, effects_for: dict | None
    ) -> bool:
        """将许可写入已装配执行器使用的同一目录。"""
        return self._access.registry.configure_host(principal, contract, enabled, effects_for)
