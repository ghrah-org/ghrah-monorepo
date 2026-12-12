"""把内核定向发信工具接到 Project 的受信授权与提交路径。"""

from ghrah.ability.records import JsonValue
from ghrah.agents.directory import AgentRun
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.kernel_client import KernelClient

from .contracts import MANAGED_SEND, PROJECT_MOUNT
from .project_sources import ProjectSources
from .provider_calls import call_provider


class DirectedMessageTool:
    """使用活跃调用的可信来源执行发信，不接受模型指定发件人。"""

    def __init__(self, core: Core, caller: KernelClient) -> None:
        self._sources = ProjectSources(core.agents)
        self._core, self._caller = core, caller

    async def send(self, run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        """将轮次地址与模型提供的接收目标和正文分别交付 Subject。"""
        address = self._core.active_managed_call(run)
        if address is None:
            raise CoreError("ABILITY_DENIED", "定向发信需要受管轮次的逻辑调用")
        project = self._sources.source_project(run.agent_id)
        try:
            return await call_provider(
                self._caller,
                f"{PROJECT_MOUNT}/projects/{project}",
                MANAGED_SEND,
                {"address": address.wire(), "arguments": arguments},
                timeout_ms=5000,
            )
        except CoreError as exc:
            if exc.code in ("PROVIDER_UNAVAILABLE", "CORE_UNAVAILABLE"):
                raise CoreError("TOOL_EFFECT_UNKNOWN", "定向发信的提交结果待确认") from exc
            raise
