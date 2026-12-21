"""把内核定向发信工具接到 Project 的受信授权与提交路径。"""

from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.contracts import (
    MANAGED_SEND,
    PROJECT_MOUNT,
    SUBJECT_PRINCIPAL,
)
from ghrah.project_runtime.provider_calls import call_provider
from ghrah_kernel.kernel_client import KernelClient


class DirectedMessageTool:
    """使用活跃调用的可信来源执行发信，不接受模型指定发件人。"""

    def __init__(self, core: Core, caller: KernelClient) -> None:
        self._core, self._caller = core, caller

    async def send(self, run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        """将轮次地址与模型提供的接收目标和正文分别交付 Subject。"""
        address = self._core.active_managed_call(run)
        if address is None:
            raise CoreError("ABILITY_DENIED", "定向发信需要受管轮次的逻辑调用")
        self._core.agents.require_owner(SUBJECT_PRINCIPAL, run.agent_id)
        try:
            return await call_provider(
                self._caller,
                PROJECT_MOUNT,
                MANAGED_SEND,
                {"address": address.wire(), "arguments": arguments},
                timeout_ms=5000,
            )
        except CoreError as exc:
            if exc.code in ("PROVIDER_UNAVAILABLE", "CORE_UNAVAILABLE"):
                raise CoreError("TOOL_EFFECT_UNKNOWN", "定向发信的提交结果待确认") from exc
            raise
