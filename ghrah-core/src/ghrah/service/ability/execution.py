"""能力工具执行服务：按冻结声明或发现结果复核授权，再路由到受管或旧执行入口。"""

import json
from collections.abc import Callable

from ghrah.legacy.ability.execution.invocation import HostInvocation
from ghrah.legacy.ability.records import (
    BoundTool,
    JsonValue,
    ToolOutcome,
    ToolRef,
    encode_tool_json,
)
from ghrah.legacy.ability.system_entries import generic_target
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah.legacy.errors import CoreError
from ghrah.ports.ability import ToolExecutionPort


class ToolExecutionService:
    """执行前复核绑定与授权，再分别处理组件、受管宿主和旧处理器调用。"""

    def __init__(self, access: ToolExecutionPort) -> None:
        """注入授权、运行时装配与处理器入口端口。"""
        self._access = access

    async def execute(
        self,
        run: AgentRun,
        bound: BoundTool,
        arguments: dict[str, JsonValue],
        *,
        managed: bool = False,
        address: ManagedCallAddress | None = None,
        approval: ApprovedPlan | None = None,
        check_claim: Callable[[], object] | None = None,
        tool_call_id: str | None = None,
    ) -> ToolOutcome:
        """重新核定精确绑定与受管只读来源，再由宿主执行工具。"""

        def authorize() -> None:
            if check_claim is not None:
                check_claim()
            self._access.require_run(run)
            if not self._access.binding_current(run.agent_id, bound, managed=managed):
                raise CoreError("ABILITY_DENIED", "工具绑定已失效")

        if managed:
            return await self._execute_managed(
                run, bound.ref, arguments, address, approval, authorize, tool_call_id
            )
        authorize()
        return await self._invoke(run, bound.ref, arguments)

    async def execute_on_demand(
        self,
        run: AgentRun,
        ref: ToolRef,
        arguments: dict[str, JsonValue],
        *,
        address: ManagedCallAddress,
        approval: ApprovedPlan | None,
        authorize_call: Callable[[], None],
        tool_call_id: str | None = None,
    ) -> ToolOutcome:
        """用原调用地址执行已固定的精确成员，发出效果前复核授权。"""

        def authorize() -> None:
            authorize_call()
            self._access.require_run(run)
            if not generic_target(ref) or not self._access.explain(run.agent_id, ref).allowed:
                raise CoreError("ABILITY_DENIED", "按需调用目标未获授权")

        return await self._execute_managed(
            run, ref, arguments, address, approval, authorize, tool_call_id
        )

    async def _execute_managed(
        self,
        run: AgentRun,
        ref: ToolRef,
        arguments: dict[str, JsonValue],
        address: ManagedCallAddress | None,
        approval: ApprovedPlan | None,
        authorize: Callable[[], None],
        tool_call_id: str | None,
    ) -> ToolOutcome:
        """在受管入口上复核定权，并拒绝直调事务动作或缺失调用地址的请求。"""
        authorize()
        if not self._access.managed_declarable(ref) or not self._access.trusted_managed(ref):
            raise CoreError("TOOL_UNAVAILABLE", "受管工具的执行入口不可用")
        if self._access.transactional_action(ref):
            raise CoreError("ABILITY_DENIED", "该动作须通过轮次的专用结算入口")
        if self._access.component_declares(ref):
            if address is None:
                raise CoreError("ABILITY_DENIED", "组件工具执行缺少受管调用地址")
            return await self._access.execute_component(
                ref, address, arguments, approval=approval, authorize=authorize
            )
        handler = self._access.hosted_handler(ref)
        if handler is not None:
            if address is None or tool_call_id is None:
                raise CoreError("ABILITY_DENIED", "执行端口缺少原领取或调用编号")

            def authorize_host() -> None:
                authorize()
                if not self._access.hosted_current(ref, handler):
                    raise CoreError("TOOL_UNAVAILABLE", "受管来源已重新装配")

            invocation = HostInvocation(tool_call_id, address, authorize_host)
            payload = json.loads(encode_tool_json(arguments))
            try:
                result = await handler(run, payload, invocation)
            except CoreError:
                raise
            except Exception:
                raise CoreError("TOOL_FAILED", "受管来源执行失败") from None
            return json.loads(encode_tool_json(result))
        return await self._invoke(run, ref, arguments)

    async def execute_granted(
        self, run: AgentRun, ref: ToolRef, arguments: dict[str, JsonValue]
    ) -> ToolOutcome:
        """直接调用当前绑定的精确成员，适用于模型发现后的一次性调用。"""
        self._access.require_run(run)
        if not self._access.explain(run.agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "能力成员授权已失效")
        self._access.require_bound_member(run.agent_id, ref)
        return await self._invoke(run, ref, arguments)

    async def _invoke(
        self, run: AgentRun, ref: ToolRef, arguments: dict[str, JsonValue]
    ) -> ToolOutcome:
        """校验旧处理器参数并统一包装执行异常与结果。"""
        handler = self._access.raw_handler(ref)
        if handler is None:
            raise CoreError("TOOL_UNAVAILABLE", "当前宿主没有该工具的执行入口")
        if not isinstance(arguments, dict):
            raise CoreError("INVALID_TOOL_JSON", "工具调用参数必须是 JSON 对象")
        payload = json.loads(encode_tool_json(arguments))
        try:
            result = await handler(run, payload)
        except CoreError:
            raise
        except Exception as exc:
            raise CoreError("TOOL_FAILED", "工具执行失败") from exc
        if isinstance(result, TurnCompletion):
            return result
        return json.loads(encode_tool_json(result))
