# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Ability 执行器：将 Ability 执行从 Agent 循环中解耦。

核心设计：
- AbilityExecutor 是 Ability 执行的抽象接口
- LocalAbilityExecutor 在 Core 端本地执行 Ability（单体模式）

持久轮次的 HITL 请求先落库，再创建等待者并发布事件。审批提交后唤醒等待者，
执行器回读持久结论。独立内存模式通过 Future 接收结果。
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ghrah.protocol.permission_control import PermissionEffect

from ghrah.ability.execution.execution_services import CONTEXT_MANAGER, ExecutionServices
from ghrah.ability.execution.hook_runner import HookRunner
from ghrah.ability.execution.hook_store import HookStore
from ghrah.ability.execution.hooks import HookPoint, HookResult
from ghrah.ability.execution.invocation import MemberReference, OperationCall
from ghrah.ability.paths import ABILITY_PATH_SPECS
from ghrah.ability.permissions.authority.model import (
    PermissionDecision,
    PermissionVerdict,
    arguments_digest,
)
from ghrah.ability.permissions.authority.shadow import compare as compare_permission_shadow
from ghrah.ability.permissions.authority.shadow import record as record_permission_shadow
from ghrah.chat.content import ToolCallBlock
from ghrah.context.turn import TurnRevokedError
from ghrah.core.ability_protocol import AbilityProtocol
from ghrah.core.event_publisher import EventPublisher
from ghrah.core.events import HITLRequestEvent, HITLResolvedEvent, TurnWaitingHitlEvent
from ghrah.core.hitl import DEFAULT_HITL_TIMEOUT, HITLFutureStore, HITLPromiseRegistry, HITLResult
from ghrah.types.results import ActionOutcome, ActionResult

if TYPE_CHECKING:
    from ghrah.ability.execution.hooks import Hook
    from ghrah.context.manager import ContextManager

logger = logging.getLogger(__name__)

__all__ = [
    "AbilityExecutor",
    "HitlOutcome",
    "HITLWaitResult",
    "LocalAbilityExecutor",
]

HitlOutcome = Literal["approved", "rejected", "timeout", "storage_error"]


@dataclass(frozen=True)
class HITLWaitResult:
    """HITL 等待终态回执（携带归因字段）。

    agent 侧错误自足的最小信息面：outcome 之外附 promise_id / tool_call_id
    （并行工具调用各自超时时可归因到具体调用），rejected 时携带审批人
    拒绝理由（HITLResult.result 中 unit 组装的 {"reason": ...}）。
    timeout 且熔断降级生效时 degraded=True（等待已缩短，错误信息引导
    agent 收敛）。
    """

    outcome: HitlOutcome
    promise_id: str = ""
    tool_call_id: str = ""
    reason: Any = None
    degraded: bool = False
    degraded_timeout: float = 0.0


class AbilityExecutor(ABC):
    """Ability 执行器接口 — 将执行与 Agent 循环解耦。

    默认实现为 LocalAbilityExecutor（在 Core 端直接执行 Ability + HITL）。

    子类必须实现：
    - execute_ability(): 执行单个 Ability
    - execute_tool_calls(): 执行一组 tool_calls
    - handle_hitl_hook_result(): 处理 HITL Hook 结果
    - update_hooks(): 同步 Hook 列表
    - update_event_publisher(): 同步事件发布器
    - receive_hitl_response(): 接收 HITL 审批结果
    """

    @abstractmethod
    async def execute_ability(
        self,
        ability: AbilityProtocol,
        call: OperationCall,
        services: ExecutionServices,
    ) -> ActionResult:
        """执行单个 Ability。

        Args:
            ability: 要执行的 Ability 实例
            call: 本次调用的值对象（成员、参数、``tool_call_id``、受信身份）
            services: 执行期服务表

        Returns:
            执行结果
        """
        ...

    @abstractmethod
    async def execute_tool_calls(
        self,
        tool_calls: list[ToolCallBlock],
        abilities: dict[str, AbilityProtocol],
        accumulated_data: dict[str, Any],
        context_manager: ContextManager,
        last_action_result: ActionResult | None = None,
        invocation_factory: Any = None,
    ) -> list[dict]:
        """执行一组 tool_calls，返回结果列表。

        每个 tool_call 映射到对应的 Ability 执行。

        Args:
            tool_calls: LLM 返回的 ToolCallBlock 列表
            abilities: 已注册的 Ability 字典
            accumulated_data: 累积数据
            context_manager: 上下文管理器
            last_action_result: 上一次 action 的结果（由 ActorAgent 从 IterationState 显式传入）
            invocation_factory: 装配者提供的调用构造器
                ``(ability, arguments, accumulated_data, tool_call_id=...) -> (call, services)``；
                受信身份由它绑定，执行器不自行推导。

        Returns:
            结果列表，每个 dict 包含 "ability_name", "action_result", "tool_call_id"
        """
        ...

    @abstractmethod
    async def handle_hitl_hook_result(
        self,
        hook_result: HookResult,
        call: OperationCall,
        services: ExecutionServices,
    ) -> HITLWaitResult:
        """处理 HITL Hook 结果。

        当 PRE_EXECUTE Hook 返回 should_continue=False 且 requires_hitl=True 时，
        执行器需要决定如何处理：单体模式创建 Future 等待审批，分布式模式委托给 Subject。

        Args:
            hook_result: Hook 返回的结果
            call: 本次调用的值对象
            services: 执行期服务表

        Returns:
            审批回执：outcome（"approved" / "rejected" / "timeout" / "storage_error"）
            附 promise_id / tool_call_id / 拒绝理由（归因字段）
        """
        ...

    @abstractmethod
    def update_hooks(self, hooks: list[Hook]) -> None:
        """同步更新 Hook 列表。

        当 Agent 注册/反注册 Ability 时，需要同步更新执行器的 Hook 列表。

        Args:
            hooks: 最新的 Hook 列表
        """
        ...

    @abstractmethod
    def update_event_publisher(self, publisher: EventPublisher) -> None:
        """同步更新事件发布器。

        当 Agent 的事件发布器变更时，需要同步更新执行器的事件发布器。

        Args:
            publisher: 新的事件发布器
        """
        ...

    @abstractmethod
    def receive_hitl_response(
        self,
        ability_name: str,
        tool_call_id: str,
        approved: bool,
        result: Any = None,
    ) -> bool:
        """接收 HITL 审批结果。

        当 Observer 审批 HITL 请求后，通过此方法 resolve 对应的 Future。
        由 LocalAbilityExecutor 处理。

        Args:
            ability_name: Ability 名称
            tool_call_id: 工具调用 ID
            approved: 是否批准
            result: 审批附加结果

        Returns:
            是否成功解析 Future
        """
        ...


class LocalAbilityExecutor(AbilityExecutor):
    """本地执行器 — 在 Core 端直接执行 Ability。

    负责 PRE_EXECUTE / POST_EXECUTE Hook、HITL 等待及本地 I/O 操作。

    用于单体模式（ghrah-core 独立使用）。
    """

    def __init__(
        self,
        agent_name: str,
        hooks: list[Hook] | None = None,
        hook_runner: HookRunner | None = None,
        event_publisher: EventPublisher | None = None,
        hitl_timeout: float = DEFAULT_HITL_TIMEOUT,
        workspace_root: str | None = None,
        hitl_promise_registry: HITLPromiseRegistry | None = None,
        supervisor: Any = None,
        hitl_consecutive_timeout_limit: int = 0,
        hitl_degraded_timeout: float = 30.0,
    ) -> None:
        """初始化本地执行器。

        Args:
            agent_name: Agent 名称（用于 HITL Future 的 key）
            hooks: 已注册的 Hook 列表
            hook_runner: 可选共享 HookRunner（由 ActorAgent 注入）
            event_publisher: 事件发布器（默认 NullEventPublisher）
            hitl_timeout: HITL 等待超时时间（秒），负值表示无限等待
            workspace_root: 工作区根目录，用于将相对路径解析到沙盒内（None 表示不解析）
            hitl_promise_registry: HITL promise 注册表（CoreUnit 注入，unit 命令面
                按 promise_id 翻译回三元组；None 时 standalone 模式跳过注册）
            supervisor: Supervisor 引用（tool-call 路径注入集群上下文用；
                None 时集群类 ability 在 LLM 工具调用下按 standalone 报错指路）
            hitl_consecutive_timeout_limit: 连续超时熔断阈值（连续 N 次超时后
                后续等待降级为 hitl_degraded_timeout；0 = 禁用）
            hitl_degraded_timeout: 熔断降级后的 HITL 等待秒数
        """
        self._agent_name = agent_name
        self._deferred_invocations: dict[str, list[tuple[OperationCall, ExecutionServices]]] = {}
        self._hook_store = HookStore()
        if hooks:
            self._hook_store.add_hooks(HookStore.AGENT_OWNER, hooks)
        self._hook_runner = hook_runner or HookRunner(self._hook_store)
        if event_publisher is not None:
            self._event_publisher: EventPublisher = event_publisher
        else:
            from ghrah.core.event_publisher import NullEventPublisher

            self._event_publisher = NullEventPublisher()
        self._hitl_store = HITLFutureStore()
        self._hitl_timeout = hitl_timeout
        self._workspace_root = Path(workspace_root).resolve() if workspace_root else None
        self._hitl_promise_registry = hitl_promise_registry
        self._supervisor = supervisor
        # 连续超时熔断（per-agent，零隐式默认禁用）：审批人不在场时避免
        # 每次 300s 空等；任何 approve/reject 即复位（不硬快速失败，
        # 避免"离线误判 + 无法解除"的解除信号死锁）
        self._hitl_timeout_limit = hitl_consecutive_timeout_limit
        self._hitl_degraded_timeout = hitl_degraded_timeout
        self._consecutive_hitl_timeouts = 0

    @property
    def hitl_store(self) -> HITLFutureStore:
        """获取 HITL Future 存储（供外部 resolve 使用）。"""
        return self._hitl_store

    @property
    def hitl_promise_registry(self) -> HITLPromiseRegistry | None:
        """获取 HITL promise 注册表（无注入时为 None，standalone 兼容）。"""
        return self._hitl_promise_registry

    def update_hitl_promise_registry(self, registry: HITLPromiseRegistry) -> None:
        """同步更新 HITL promise 注册表（CoreUnit spawn 后 best-effort 注入）。"""
        self._hitl_promise_registry = registry

    def update_hooks(self, hooks: list[Hook]) -> None:
        """兼容旧接口：替换本地私有 HookStore 中的 hooks。

        Args:
            hooks: 最新的 Hook 列表
        """
        self._hook_store.remove_owner(HookStore.AGENT_OWNER)
        self._hook_store.add_hooks(HookStore.AGENT_OWNER, hooks)

    def update_hook_runner(self, hook_runner: HookRunner) -> None:
        """Use the agent-level HookRunner after ActorAgent wires shared storage."""

        self._hook_runner = hook_runner

    def update_event_publisher(self, publisher: EventPublisher) -> None:
        """同步更新事件发布器。

        Args:
            publisher: 新的事件发布器
        """
        self._event_publisher = publisher

    async def execute_ability(
        self,
        ability: AbilityProtocol,
        call: OperationCall,
        services: ExecutionServices,
    ) -> ActionResult:
        """执行单个 Ability，包含 PRE_EXECUTE 和 POST_EXECUTE Hook。

        如果 PRE_EXECUTE Hook 返回 should_continue=False 且包含 HITL 请求，
        会创建 Future 等待审批结果。

        Args:
            ability: 要执行的 Ability 实例
            call: 本次调用的值对象
            services: 执行期服务表

        Returns:
            执行结果

        Raises:
            HookError: Hook 执行出错时
        """
        prepare = getattr(ability, "prepare_call", None)
        if callable(prepare):
            call = prepare(call)
        else:
            call = call.with_member(MemberReference(member=ability.name))
        check = getattr(ability, "check_call", None)
        if callable(check):
            denied = check(call, services)
            if denied is not None:
                return denied

        prepare_arguments = getattr(ability, "prepare_arguments", None)
        if callable(prepare_arguments):
            call = await prepare_arguments(call)

        # 内核权限审查阶段：在参数准备之后、PRE_EXECUTE 之前。
        # 该阶段不扩展 HookPoint，旧权限 Hook 在 v2 下不挂载。
        reviewer = getattr(ability, "permission_reviewer", None)
        decision: PermissionDecision | None = None
        if reviewer is not None:
            try:
                decision = await reviewer.begin(call)
            except TurnRevokedError:
                raise
            except Exception:
                logger.exception("Permission review failed for %s", call.member.member)
                if reviewer.enforce:
                    return ActionResult(
                        outcome=ActionOutcome.FAILURE,
                        data={"error": "Permission review unavailable"},
                    )
        if decision is not None and decision.enforce:
            denial = await self._enforce_permission_review(decision, reviewer, call, services)
            if denial is not None:
                return denial

        # PRE_EXECUTE hook（ability 级）
        hook_result = await self._hook_runner.run(HookPoint.PRE_EXECUTE, call, services)

        # 审查之后、执行之前，参数不得被改写；批准只覆盖被审查的那一份参数。
        if decision is not None and decision.enforce:
            if arguments_digest(call.arguments) != decision.verdict.arguments_digest:
                decision = reviewer.re_review(decision, arguments=call.arguments)
                if decision.verdict.decision is not PermissionEffect.ALLOW:
                    return self._permission_failure(
                        decision.verdict, prefix="Parameters changed after review"
                    )

        if decision is not None and not decision.enforce:
            try:
                if arguments_digest(call.arguments) != decision.verdict.arguments_digest:
                    decision = reviewer.re_review(decision, arguments=call.arguments)
                record_permission_shadow(
                    compare_permission_shadow(
                        agent=self._agent_name,
                        call=call,
                        decision=decision,
                        hook_result=hook_result,
                    )
                )
            except TurnRevokedError:
                raise
            except Exception:
                logger.exception("Shadow permission comparison failed for %s", call.member.member)

        # 处理 Hook 结果
        if hook_result is not None:
            if not hook_result.should_continue:
                if hook_result.requires_hitl:
                    # 需要 HITL 审批：创建 Future 等待人工审批
                    hitl_wait = await self.handle_hitl_hook_result(hook_result, call, services)
                    if hitl_wait.outcome != "approved":
                        return self._hitl_wait_failure(hitl_wait, call, hook_result.message)
                    # HITL 批准，继续执行
                else:
                    # 直接拦截，不进入 HITL 等待流程
                    return ActionResult(
                        outcome=ActionOutcome.FAILURE,
                        data={
                            "error": hook_result.message or "Execution blocked by hook",
                        },
                    )
            elif hook_result.route_to:
                # 路由到其他 ability
                return ActionResult(
                    outcome=ActionOutcome.DELEGATE,
                    data={"route_to": hook_result.route_to},
                    next_action_hint=hook_result.route_to,
                )
        # HookRunner 已把 modified_context 合并进 LOOP 服务里的循环数据。

        # 执行 Ability
        action_result = await ability.execute(call, services)

        pending = action_result.data.get("await_reply")
        if pending:
            pending["tool_args"] = dict(call.arguments)
            self._deferred_invocations.setdefault(pending["message_id"], []).append(
                (call, services)
            )
            return action_result

        # POST_EXECUTE hook（ability 级）
        await self._hook_runner.run(HookPoint.POST_EXECUTE, call, services, action_result)

        return action_result

    async def finish_deferred(
        self,
        message_id: str,
        call: OperationCall,
        services: ExecutionServices,
        result: ActionResult,
    ) -> None:
        """持久同步回复确定后执行原 POST_EXECUTE，恢复时不重跑 PRE/工具。"""
        originals = self._deferred_invocations.pop(message_id, [(call, services)])
        for original_call, original_services in originals:
            await self._hook_runner.run(
                HookPoint.POST_EXECUTE, original_call, original_services, result
            )

    def clear_deferred(self) -> None:
        """接收作用域结束时释放未完成 Hook 上下文，持久检查点仍可恢复。"""
        self._deferred_invocations.clear()

    async def execute_routed(
        self, ability: AbilityProtocol, call: OperationCall, services: ExecutionServices
    ) -> ActionResult:
        """包装入口按目标成员解析路径，再走与原生工具相同的执行及审批。"""
        arguments = self._resolve_paths(
            call.arguments, getattr(ability, "member", "") or ability.name
        )
        routed = replace(call, arguments=arguments, arguments_prepared=False)
        return await self.execute_ability(ability, routed, services)

    async def execute_tool_calls(
        self,
        tool_calls: list[ToolCallBlock],
        abilities: dict[str, AbilityProtocol],
        accumulated_data: dict[str, Any],
        context_manager: ContextManager,
        last_action_result: ActionResult | None = None,
        invocation_factory: Any = None,
    ) -> list[dict]:
        """执行一组 tool_calls，返回结果列表。

        多个 tool_calls 使用 asyncio.gather 并行执行。
        子任务的取消信号（CancelledError 等 BaseException）原样传播，
        不折算为结果或普通错误。

        Args:
            tool_calls: LLM 返回的 ToolCallBlock 列表
            abilities: 已注册的 Ability 字典
            accumulated_data: 累积数据
            context_manager: 上下文管理器
            last_action_result: 上一次 action 的结果（由 ActorAgent 从 IterationState 显式传入）
            invocation_factory: 装配者提供的调用构造器（受信身份由它绑定）

        Returns:
            结果列表，每个 dict 包含 "ability_name", "action_result", "tool_call_id"
        """
        if invocation_factory is None:
            raise RuntimeError("execute_tool_calls 需要装配者提供的调用构造器")
        results: list[dict] = []
        tool_call_tasks: list[tuple[AbilityProtocol, dict[str, Any], str]] = []
        task_ability_names: list[str] = []

        for tc in tool_calls:
            ability_name = tc.name
            ability_args = tc.arguments
            tool_call_id = tc.id

            ability = abilities.get(ability_name)
            if ability is None:
                logger.debug(
                    "AbilityExecutor: unknown ability '%s' for tool_call %s → recorded as failure",
                    ability_name,
                    tool_call_id,
                )
                # 未知 ability，直接记录失败结果
                results.append(
                    {
                        "ability_name": ability_name,
                        "action_result": ActionResult(
                            outcome=ActionOutcome.FAILURE,
                            data={"error": f"Unknown ability: {ability_name}"},
                        ),
                        "tool_call_id": tool_call_id,
                    }
                )
                continue

            tool_call_tasks.append((ability, ability_args, tool_call_id))
            task_ability_names.append(ability_name)

        if tool_call_tasks:
            logger.debug(
                "AbilityExecutor: executing %d tool_call(s) in parallel: %s",
                len(tool_call_tasks),
                ", ".join(f"{a.name}({str(args)[:80]})" for a, args, _ in tool_call_tasks),
            )
            # 为每个 ability 构造独立的调用对象与服务表
            raw_results = await asyncio.gather(
                *[
                    self._execute_single(
                        ability,
                        args,
                        accumulated_data,
                        context_manager,
                        last_action_result,
                        invocation_factory,
                        tool_call_id=_tc_id,
                    )
                    for ability, args, _tc_id in tool_call_tasks
                ],
                return_exceptions=True,
            )
            for r in raw_results:
                if isinstance(r, TurnRevokedError):
                    # 中止是控制流：不得折算为工具失败，否则旧循环会继续跑到提交边界。
                    raise r
            for i, r in enumerate(raw_results):
                if isinstance(r, BaseException) and not isinstance(r, Exception):
                    # 取消等控制流信号不是动作结果：原样重抛，交上层取消
                    # 路径处理——否则下方 r["tool_call_id"] 将抛 TypeError，
                    # 取消以错误形状崩溃
                    raise r
                if isinstance(r, Exception):
                    results.append(
                        {
                            "ability_name": task_ability_names[i],
                            "action_result": ActionResult(
                                outcome=ActionOutcome.FAILURE,
                                data={"error": str(r)},
                            ),
                            "tool_call_id": tool_call_tasks[i][2],
                        }
                    )
                else:
                    r["tool_call_id"] = tool_call_tasks[i][2]
                    results.append(r)

        for entry in results:
            result = entry.get("action_result")
            logger.debug(
                "AbilityExecutor: '%s' -> %s",
                entry.get("ability_name", "?"),
                getattr(getattr(result, "outcome", None), "value", "?"),
            )
        return results

    async def _execute_single(
        self,
        ability: AbilityProtocol,
        tool_args: dict[str, Any],
        accumulated_data: dict[str, Any],
        context_manager: ContextManager,
        last_action_result: ActionResult | None,
        invocation_factory: Any,
        *,
        tool_call_id: str = "",
    ) -> dict:
        """执行单个 ability（用于并行执行），调用对象由装配者构造。

        Args:
            ability: 要执行的 ability 实例
            tool_args: 工具调用参数
            accumulated_data: 累积数据
            context_manager: 上下文管理器
            last_action_result: 上一次 action 的结果（由 ActorAgent 从 IterationState 显式传入）
            invocation_factory: 装配者提供的调用构造器
            tool_call_id: 模型调用标识

        Returns:
            dict 包含 "ability_name" 和 "action_result"
        """
        # 表面工具名可能与成员键不同（跨包撞名时会被限定）；路径规格按成员键
        # 解析，不能把模型看到的工具名当成员身份。
        spec_name = getattr(ability, "member", "") or ability.name
        resolved_args = self._resolve_paths(tool_args, spec_name)

        call, services = invocation_factory(
            ability,
            resolved_args,
            accumulated_data,
            tool_call_id=tool_call_id,
        )
        action_result = await self.execute_ability(ability, call, services)

        return {"ability_name": ability.name, "action_result": action_result}

    def _resolve_paths(self, tool_args: dict[str, Any], ability_name: str) -> dict[str, Any]:
        """将 tool_args 中的相对路径解析到 workspace_root 下。

        如果 workspace_root 未设置，直接返回原 tool_args。
        仅对 ABILITY_PATH_SPECS 中已知的路径参数进行解析，
        绝对路径保持不变。

        Args:
            tool_args: LLM 工具调用参数
            ability_name: Ability 名称

        Returns:
            解析后的 tool_args（副本）
        """
        if self._workspace_root is None:
            return tool_args

        spec = ABILITY_PATH_SPECS.get(ability_name)
        if spec is None:
            return tool_args

        resolved = dict(tool_args)
        for key in spec.path_keys:
            value = resolved.get(key)
            if value and isinstance(value, str) and not Path(value).is_absolute():
                resolved[key] = str((Path(self._workspace_root) / value).resolve())
        for key in spec.working_dir_keys:
            value = resolved.get(key)
            if value and isinstance(value, str) and not Path(value).is_absolute():
                resolved[key] = str((Path(self._workspace_root) / value).resolve())

        return resolved

    @staticmethod
    def _hitl_attribution(hitl_wait: HITLWaitResult, call: OperationCall) -> str:
        """组装超时错误的归因片段（ability + 调用参数摘要 + promise/tool_call id）。

        并行工具调用各自超时时，LLM 凭参数摘要与 id 将报错归因到具体调用。
        摘要取参数中的 command / file_path / dir_path，无则退成员名。
        """
        args = call.arguments
        summary = (
            args.get("command") or args.get("file_path") or args.get("dir_path") or args.get("path")
        )
        if summary:
            target = f"{call.member.member}({summary})"
        else:
            target = call.member.member
        return (
            f"ability={target}, promise_id={hitl_wait.promise_id}, "
            f"tool_call_id={hitl_wait.tool_call_id}"
        )

    @staticmethod
    def _extract_reject_reason(reason: Any) -> str:
        """从 HITLResult.result 提取审批人拒绝理由（unit 组装的 {"reason": ...}）。"""
        if isinstance(reason, dict):
            value = reason.get("reason")
            return value.strip() if isinstance(value, str) else ""
        return reason.strip() if isinstance(reason, str) and reason.strip() else ""

    async def _enforce_permission_review(
        self,
        decision: PermissionDecision,
        reviewer: Any,
        call: OperationCall,
        services: ExecutionServices,
    ) -> ActionResult | None:
        """执行审查判定；需要审批时等待人工，批准后用同一快照复核。

        Returns:
            需要中止时返回失败结果；放行时返回 ``None``。
        """
        verdict = decision.verdict
        if verdict.decision is PermissionEffect.DENY:
            return self._permission_failure(verdict)
        if verdict.decision is not PermissionEffect.ASK:
            return None
        wait = await self._await_hitl_request(
            call,
            services,
            reason=self._permission_ask_message(verdict),
        )
        if wait.outcome != "approved":
            return self._hitl_wait_failure(wait, call, verdict.reason)
        reviewed = reviewer.re_review(decision, approved=True)
        if reviewed.verdict.decision is not PermissionEffect.ALLOW:
            return self._permission_failure(
                reviewed.verdict, prefix="Approval did not clear the permission review"
            )
        return None

    @staticmethod
    def _permission_ask_message(verdict: PermissionVerdict) -> str:
        """组装审批卡片说明：三态原因与策略修订。"""
        return (
            f"Permission review requires approval: {verdict.reason} "
            f"(policy_revision={verdict.policy_revision})"
        )

    @staticmethod
    def _permission_failure(
        verdict: PermissionVerdict, *, prefix: str = "Permission denied"
    ) -> ActionResult:
        """把拒绝判定转换为模型可读的失败回执。"""
        return ActionResult(
            outcome=ActionOutcome.FAILURE,
            data={
                "error": (
                    f"{prefix}: {verdict.reason} (policy_revision={verdict.policy_revision})"
                ),
                "permission_revision": verdict.policy_revision,
                "permission_matched_rule_id": verdict.matched_rule_id,
            },
        )

    def _hitl_wait_failure(
        self, hitl_wait: HITLWaitResult, call: OperationCall, fallback_message: str | None
    ) -> ActionResult:
        """把 HITL 拒绝、超时或存储失败翻译成失败回执。

        人工拒绝或等待超时——错误信息区分两者，超时不得折算成"用户拒绝"
        信号进 LLM 上下文。
        """
        attribution = self._hitl_attribution(hitl_wait, call)
        if hitl_wait.outcome == "storage_error":
            return ActionResult(
                outcome=ActionOutcome.FAILURE,
                data={
                    "error": f"Could not confirm HITL storage state; {attribution}",
                    "hitl_storage_error": True,
                    "promise_id": hitl_wait.promise_id,
                    "tool_call_id": hitl_wait.tool_call_id,
                },
            )
        if hitl_wait.outcome == "timeout":
            if hitl_wait.degraded:
                error_msg = (
                    f"HITL approval timed out after "
                    f"{hitl_wait.degraded_timeout}s (degraded wait; approval "
                    f"channel likely offline after {self._hitl_timeout_limit}+ "
                    f"consecutive timeouts); {attribution}; consider wrapping "
                    f"up and calling end_task instead of requesting more "
                    f"approvals"
                )
            else:
                error_msg = (
                    f"HITL approval timed out after {self._hitl_timeout}s "
                    f"with no response delivered; {attribution}"
                )
            return ActionResult(
                outcome=ActionOutcome.FAILURE,
                data={
                    "error": error_msg,
                    "hitl_timeout": True,
                    "hitl_degraded": hitl_wait.degraded,
                    "promise_id": hitl_wait.promise_id,
                    "tool_call_id": hitl_wait.tool_call_id,
                },
            )
        # 人工拒绝：优先透传审批人填写的理由（unit 组装进
        # HITLResult.result），无理由时退回调用方提供的拦截原因。
        reason = self._extract_reject_reason(hitl_wait.reason)
        error_msg = (
            f"HITL request rejected by human: {reason}"
            if reason
            else (fallback_message or "Execution blocked by HITL")
        )
        return ActionResult(
            outcome=ActionOutcome.FAILURE,
            data={
                "error": error_msg,
                "hitl_rejected": True,
                "promise_id": hitl_wait.promise_id,
                "tool_call_id": hitl_wait.tool_call_id,
            },
        )

    async def handle_hitl_hook_result(
        self,
        hook_result: HookResult,
        call: OperationCall,
        services: ExecutionServices,
    ) -> HITLWaitResult:
        """旧 PRE_EXECUTE HITL Hook 的适配器；等待逻辑与审查阶段共用。"""
        return await self._await_hitl_request(
            call,
            services,
            reason=hook_result.message or "",
            shell_remember=hook_result.shell_remember,
        )

    async def _await_hitl_request(
        self,
        call: OperationCall,
        services: ExecutionServices,
        *,
        reason: str,
        shell_remember: Any = None,
    ) -> HITLWaitResult:
        """登记审批请求后发布事件，等待人工审批或超时。"""
        tool_call_id = call.tool_call_id or uuid.uuid4().hex
        promise_id = uuid.uuid4().hex
        finite_wait = math.isfinite(self._hitl_timeout) and self._hitl_timeout >= 0
        degraded = (
            finite_wait
            and self._hitl_timeout_limit > 0
            and self._consecutive_hitl_timeouts >= self._hitl_timeout_limit
        )
        configured_timeout = self._hitl_degraded_timeout if degraded else self._hitl_timeout
        wait_timeout = configured_timeout if 0 <= configured_timeout < math.inf else None
        deadline_at = (
            (datetime.now(UTC) + timedelta(seconds=wait_timeout)).isoformat()
            if wait_timeout is not None
            else None
        )
        cm = services.get(CONTEXT_MANAGER)
        previous_phase = cm.execution_phase if cm is not None else "unknown"
        turn_id = None
        future = None
        try:
            stored = None
            if cm is not None:
                cm.execution_phase = "waiting_hitl"
                stored = await cm.open_hitl_request(
                    promise_id=promise_id,
                    ability_name=call.member.member,
                    tool_call_id=tool_call_id,
                    tool_call=dict(call.arguments),
                    reason=reason,
                    options=shell_remember.model_dump(mode="json")
                    if shell_remember is not None
                    else {},
                    deadline_at=deadline_at,
                )
                if stored.error is not None:
                    return HITLWaitResult("storage_error", promise_id, tool_call_id)
                turn_id = stored.turn_id
            future = self._hitl_store.create_future(
                agent_name=self._agent_name,
                ability_name=call.member.member,
                tool_call_id=tool_call_id,
            )
            if self._hitl_promise_registry is not None:
                self._hitl_promise_registry.register(
                    promise_id=promise_id,
                    agent_name=self._agent_name,
                    ability_name=call.member.member,
                    tool_call_id=tool_call_id,
                )
            await self._event_publisher.publish(
                HITLRequestEvent(
                    agent_name=self._agent_name,
                    ability_name=call.member.member,
                    tool_call=dict(call.arguments),
                    context={"tool_call_id": tool_call_id},
                    promise_id=promise_id,
                    reason=reason,
                    shell_remember=shell_remember,
                    turn_id=turn_id,
                    delivery_id=stored.delivery_id if stored else None,
                    deadline_at=deadline_at,
                )
            )
            if stored and stored.changed and stored.turn_id and stored.session_id:
                try:
                    await self._event_publisher.publish(
                        TurnWaitingHitlEvent(
                            agent_name=self._agent_name,
                            turn_id=stored.turn_id,
                            session_id=stored.session_id,
                            promise_id=promise_id,
                        )
                    )
                except Exception:
                    logger.warning("Could not publish turn_waiting_hitl", exc_info=True)
            hitl_result = None
            timed_out = False
            try:
                event = cm.turn_abort_event() if cm is not None else None
                if event is None:
                    hitl_result = await asyncio.wait_for(future, timeout=wait_timeout)
                else:
                    aborted = asyncio.create_task(event.wait())
                    try:
                        done, _ = await asyncio.wait(
                            (future, aborted),
                            timeout=wait_timeout,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if event.is_set():
                            raise TurnRevokedError("turn aborted while waiting for HITL")
                        if future not in done:
                            raise TimeoutError
                        hitl_result = future.result()
                    finally:
                        aborted.cancel()
                        await asyncio.gather(aborted, return_exceptions=True)
            except TimeoutError:
                timed_out = True

            publish_resolved = True
            if cm is not None and stored is not None and stored.persisted:
                if timed_out:
                    terminal = await cm.expire_hitl_request(promise_id)
                    publish_resolved = terminal.changed
                    if terminal.error is not None:
                        terminal = await cm.read_hitl_request(promise_id)
                else:
                    publish_resolved = False
                    terminal = await cm.read_hitl_request(promise_id)
                cm.require_turn(turn_id)
                if terminal.turn_id is not None and terminal.turn_id != turn_id:
                    raise TurnRevokedError("HITL request belongs to a different turn")
                if terminal.status in ("approved", "rejected"):
                    hitl_result = HITLResult(
                        approved=terminal.status == "approved", result=terminal.resolution
                    )
                elif terminal.status == "expired":
                    hitl_result = None
                elif terminal.status in ("cancelled", "orphaned"):
                    raise TurnRevokedError("HITL request is no longer active")
                else:
                    return HITLWaitResult("storage_error", promise_id, tool_call_id)

            outcome: HitlOutcome
            if hitl_result is None:
                outcome = "timeout"
                self._consecutive_hitl_timeouts += 1
                logger.warning(
                    "HITL request timed out: ability=%s, tool_call_id=%s, consecutive=%s",
                    call.member.member,
                    tool_call_id,
                    self._consecutive_hitl_timeouts,
                )
            else:
                outcome = "approved" if hitl_result.approved else "rejected"
                self._consecutive_hitl_timeouts = 0
            if publish_resolved:
                await self._event_publisher.publish(
                    HITLResolvedEvent(
                        agent_name=self._agent_name,
                        promise_id=promise_id,
                        ability_name=call.member.member,
                        tool_call_id=tool_call_id,
                        status=outcome,
                        turn_id=turn_id,
                    )
                )
            return HITLWaitResult(
                outcome=outcome,
                promise_id=promise_id,
                tool_call_id=tool_call_id,
                reason=hitl_result.result if hitl_result is not None else None,
                degraded=degraded if outcome == "timeout" else False,
                degraded_timeout=self._hitl_degraded_timeout if outcome == "timeout" else 0.0,
            )
        finally:
            if cm is not None:
                cm.execution_phase = previous_phase
            if self._hitl_promise_registry is not None:
                self._hitl_promise_registry.remove(promise_id)
            if (
                future is not None
                and self._hitl_store.get_future(self._agent_name, call.member.member, tool_call_id)
                is future
            ):
                self._hitl_store.cancel_future(self._agent_name, call.member.member, tool_call_id)

    def receive_hitl_response(
        self,
        ability_name: str,
        tool_call_id: str,
        approved: bool,
        result: Any = None,
    ) -> bool:
        """接收 HITL 审批结果（由外部调用）。

        当 Observer 审批 HITL 请求后，通过此方法 resolve 对应的 Future。

        Args:
            ability_name: Ability 名称
            tool_call_id: 工具调用 ID
            approved: 是否批准
            result: 审批附加结果

        Returns:
            是否成功解析 Future
        """
        hitl_result = HITLResult(approved=approved, result=result)
        resolved = self._hitl_store.resolve_future(
            agent_name=self._agent_name,
            ability_name=ability_name,
            tool_call_id=tool_call_id,
            result=hitl_result,
        )
        if resolved:
            logger.info(
                f"LocalAbilityExecutor[{self._agent_name}] HITL response received: "
                f"ability={ability_name}, tool_call_id={tool_call_id}, approved={approved}"
            )
        else:
            logger.warning(
                f"LocalAbilityExecutor[{self._agent_name}] HITL response ignored "
                f"(no pending future): ability={ability_name}, tool_call_id={tool_call_id}"
            )
        return resolved
