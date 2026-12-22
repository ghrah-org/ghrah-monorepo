"""由 Core 自身提供的受管分支查询、Skill 发现、加载与受控脚本。"""

from collections.abc import Mapping

from ghrah.legacy.ability.execution.invocation import HostedTool, HostInvocation
from ghrah.legacy.ability.host import HostCall, HostOffer
from ghrah.legacy.ability.package.sources import PackageVersion
from ghrah.legacy.ability.records import JsonValue, ToolHandler, ToolRef
from ghrah.legacy.ability.registry import AbilityRegistry, ExecutorInstance
from ghrah.legacy.ability.system_entries import (
    READ_PAYLOAD,
    SCRIPT_RUNNERS,
    SEARCH_SKILLS,
    SKILL_LOADERS,
    SKILL_SEARCH,
)
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.errors import CoreError

CORE_PRINCIPAL = "local:core"
BRANCH_INFO = ToolRef("ghrah.core", "0.1.0", "branch_info")
_READS = (BRANCH_INFO, READ_PAYLOAD, SEARCH_SKILLS, SKILL_SEARCH, *SKILL_LOADERS)
_ENTRIES = (*_READS, *SCRIPT_RUNNERS)
_CONTRACT = "ghrah.core.local/v1"


class CoreHost:
    """一份内建装配持有一个本地实例，仅发布当前有执行条件的操作。"""

    def __init__(self, handlers: Mapping[ToolRef, ToolHandler], script: HostedTool) -> None:
        self._handlers = {ref: handlers[ref] for ref in _READS if ref in handlers}
        self._script = script
        self._instance: ExecutorInstance | None = None
        self._offer = HostOffer(_CONTRACT, ())

    def describe(self) -> HostOffer:
        """提供已核验的内建成员集合。"""
        return self._offer

    def sync(
        self,
        registry: AbilityRegistry,
        rows: Mapping[tuple[str, str], PackageVersion],
        declared: set[ToolRef],
        *,
        scripts: bool,
    ) -> None:
        """按内建版本登记定义，脚本许可变化时只更新活动供给。"""
        refs = [ref for ref in _ENTRIES if ref in declared]
        offer = HostOffer(
            _CONTRACT,
            tuple(
                ref for ref in refs if ref in self._handlers or (scripts and ref in SCRIPT_RUNNERS)
            ),
        )
        if self._instance is not None:
            if registry.admitted(CORE_PRINCIPAL) != self._instance or self._offer == offer:
                return
        elif not refs:
            return
        registry.declare_local(
            rows, {CORE_PRINCIPAL: HostOffer(_CONTRACT, tuple(refs))}, dispatch=SCRIPT_RUNNERS
        )
        if self._instance is None:
            self._instance = registry.next_instance(CORE_PRINCIPAL, "in-process")
            registry.admit(self._instance)
        previous, self._offer = self._offer, offer
        try:
            registry.publish(
                self._instance, self, expected_revision=registry.revision(self._instance)
            )
        except CoreError:
            self._offer = previous
            raise

    def close(self, registry: AbilityRegistry) -> None:
        """仅撤回本装配拥有的实例。"""
        if self._instance is not None:
            registry.remove_local(self._instance)
            self._instance = None
            self._offer = HostOffer(_CONTRACT, ())

    async def invoke(self, call: HostCall) -> JsonValue:
        """保持受管调用的领取地址、模型编号和派发前授权检查。"""
        if call.ref not in self._offer.refs or call.approval is not None:
            raise CoreError("ACCESS_DENIED", "Core 宿主未声明此调用")
        call.authorize()
        run = AgentRun(call.address.agent_id, call.address.instance_id)
        if call.ref in SCRIPT_RUNNERS:
            if not call.tool_call_id:
                raise CoreError("ABILITY_DENIED", "脚本缺少原始模型调用编号")
            invocation = HostInvocation(call.tool_call_id, call.address, call.authorize)
            return await self._script(run, call.arguments, invocation)
        result = await self._handlers[call.ref](run, call.arguments)
        if isinstance(result, TurnCompletion):
            raise CoreError("INVALID_TOOL_OUTPUT", "查询不能结束轮次")
        return result
