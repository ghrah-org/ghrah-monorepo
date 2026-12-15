"""Agent 身份、配置和运行实例的通用管理。"""

from dataclasses import asdict

from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.assembly_members import AssemblyMember, parse_members
from ghrah.agents.creation_policy import CreationPolicy, request_fingerprint
from ghrah.agents.directory import AgentRun, AgentTemplate
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.model_options import ModelOptions
from ghrah.agents.scheduler import AgentScheduler, RunExecution
from ghrah.communication.records import TurnRecord
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import text_value


def turn_status(turn: TurnRecord) -> dict:
    """返回可用于精确控制的轮次地址和状态。"""
    delivery = turn.delivery
    return {
        "turn_id": turn.turn_id,
        "delivery_id": delivery.delivery_id,
        "agent_id": delivery.agent_id,
        "branch_id": delivery.branch_id,
        "instance_id": delivery.instance_id,
        "generation": delivery.execution_generation,
        "state": delivery.control_state,
        "pause_mode": delivery.pause_mode,
        "error": delivery.error,
    }


class AgentManagement:
    """由受信入口确认调用者和管理范围，复用同一份 Agent 运行事实。"""

    def __init__(
        self, core: Core, library: AbilityLibrary, scheduler: AgentScheduler | None = None
    ) -> None:
        self._core = core
        self._library = library
        self.scheduler = scheduler
        self._limits = scheduler.limits if scheduler else SlotLimits()

    def create(
        self,
        principal: str,
        /,
        *,
        request_id: str,
        name: str,
        model_endpoint: str | None = None,
        system_prompt: str = "",
        max_iterations: int = -1,
        communication_timeout: float = 300.0,
        model_options: dict | None = None,
        abilities: list | None = None,
    ) -> tuple[dict, bool]:
        """将初始配置、能力、默认绑定和按调用者隔离的回执一起提交。"""
        text_value(name, "Agent 名称", max_length=128)
        template = AgentTemplate(
            "default", model_endpoint, system_prompt, max_iterations, communication_timeout
        )
        options = ModelOptions.validate_wire({} if model_options is None else model_options)
        policy = CreationPolicy.parse([] if abilities is None else abilities)
        fingerprint = policy.fingerprint(
            [
                name,
                model_endpoint,
                system_prompt,
                max_iterations,
                float(communication_timeout),
                options.model_dump(exclude_none=True),
            ]
        )
        agent_id, changed = self._core.agents.create_once(
            principal=principal,
            request_id=request_id,
            fingerprint=fingerprint,
            name=name,
            template=template,
            model_options=options,
            members=lambda: policy.require_members(self._library),
            bind_defaults=lambda agent: policy.bind(self._core.abilities, agent),
        )
        return {"agent_id": agent_id, "request_id": request_id}, changed

    def create_assembly(
        self,
        principal: str,
        /,
        *,
        request_id: str,
        name: str,
        members: list,
        model_endpoint: str | None = None,
        system_prompt: str = "",
        max_iterations: int = -1,
        communication_timeout: float = 300.0,
        model_options: dict | None = None,
    ) -> tuple[dict, bool]:
        """按显式成员声明创建 Agent，并在创建事务内保存解析后的成员快照。"""
        text_value(name, "Agent 名称", max_length=128)
        declared = parse_members(members)
        template = AgentTemplate(
            "assembly",
            model_endpoint,
            system_prompt,
            max_iterations,
            communication_timeout,
        )
        options = ModelOptions.validate_wire({} if model_options is None else model_options)
        fingerprint = request_fingerprint(
            [
                name,
                model_endpoint,
                system_prompt,
                max_iterations,
                float(communication_timeout),
                options.model_dump(exclude_none=True),
                [member.to_wire() for member in declared],
            ]
        )
        resolved: tuple[AssemblyMember, ...] | None = None

        def resolve() -> tuple[AssemblyMember, ...]:
            nonlocal resolved
            if resolved is None:
                resolved = self._resolve_members(declared)
            return resolved

        agent_id, changed = self._core.agents.create_once(
            principal=principal,
            request_id=request_id,
            fingerprint=fingerprint,
            name=name,
            template=template,
            model_options=options,
            members=lambda: (
                (member.ref.package, member.ref.version, member.ref.member) for member in resolve()
            ),
            bind_defaults=lambda agent: self._bind_members(agent, resolve()),
            assembly=resolve,
        )
        return {
            "agent_id": agent_id,
            "request_id": request_id,
            "members": list(self._core.agents.assembly_members(agent_id)),
        }, changed

    def members(self, *, agent_id: str) -> tuple[dict, bool]:
        """读取 Core 保存的成员快照，并补充实时授权、默认绑定与目录状态。"""
        rows = self._core.agents.assembly_members(agent_id)
        bound = {
            tool.ref for tool in self._core.abilities.authorized_tools(agent_id, defaults_only=True)
        }
        members = []
        for row in rows:
            member = AssemblyMember.from_wire(row)
            state = self._library.state(member.ref)
            ability = self._core.abilities.explain(agent_id, member.ref)
            members.append(
                {
                    **row,
                    "granted": ability.allowed,
                    "bound": member.ref in bound,
                    "available": state is not None and state.grantable,
                }
            )
        return {"agent_id": agent_id, "members": members}, False

    def _resolve_members(self, declared: tuple[AssemblyMember, ...]) -> tuple[AssemblyMember, ...]:
        """用当前能力目录把引用态成员解析成定义态。"""
        resolved = []
        for member in declared:
            candidate = self._library.template_candidate(member.ref)
            if candidate is None:
                raise CoreError("ABILITY_UNAVAILABLE", f"能力成员不可用: {member.member}")
            expected = "operation" if member.type == "mcp" else member.type
            if candidate["kind"] != expected:
                raise CoreError("INVALID_ARGUMENT", f"成员类型与目录不一致: {member.member}")
            if member.axes.bind and not candidate["declarable"]:
                raise CoreError(
                    "TOOL_UNAVAILABLE",
                    f"默认绑定成员 {member.member} 缺少受管工具声明",
                )
            wire = self._library.member(member.ref)
            resolved.append(
                AssemblyMember(
                    namespace=wire["namespace"],
                    name=wire["name"],
                    member=wire["member"],
                    type=member.type,
                    version=wire["version"] or member.ref.version,
                    ability_type=wire["ability_type"],
                    axes=member.axes,
                    data=dict(wire["data"]),
                    binding=member.binding,
                )
            )
        return tuple(resolved)

    def _bind_members(self, agent_id: str, members: tuple[AssemblyMember, ...]) -> None:
        """在创建事务内为声明默认绑定的成员建立受管工具。"""
        for member in members:
            if member.axes.bind:
                self._core.abilities.bind_in_transaction(
                    agent_id, member.binding or member.key, member.ref, managed=True
                )

    def status(self, agent_id: str) -> tuple[dict, tuple[TurnRecord, ...], tuple[TurnRecord, ...]]:
        """读取配置、执行额度和当前轮次，保留原记录供宿主投影。"""
        agent = self._core.agents.get(agent_id)
        run = AgentRun(agent_id, agent.instance_id) if agent.instance_id else None
        active = self._core.messages.active_turns(run) if run else ()
        if run is None:
            occupied, wait_reason = 0, "agent_offline"
        elif self.scheduler is None:
            occupied, wait_reason = len(active), None
        else:
            occupied, wait_reason = self.scheduler.scheduling_status(run)
        policy = self._core.agents.execution_policy(agent_id, self._limits)
        current = active[0] if len(active) == 1 else None
        value = {
            **asdict(agent),
            "turn_id": current.turn_id if current else None,
            "executing_branch_id": current.delivery.branch_id if current else None,
            "occupied_slots": occupied,
            "turn_slots": policy.effective_slots,
            "execution_policy": policy.wire(),
            "wait_reason": wait_reason,
        }
        return value, active, self._core.messages.suspended_turns(agent_id)

    def configure_execution(
        self, *, agent_id: str, configured_slots: int | None, expected_revision: int
    ) -> tuple[dict, bool]:
        """修改并发额度，唤醒相应实例重新判断是否能领取。"""
        policy, changed = self._core.agents.configure_execution(
            agent_id,
            configured_slots=configured_slots,
            expected_revision=expected_revision,
            limits=self._limits,
        )
        if changed and self.scheduler is not None:
            self.scheduler.notify(agent_id)
        return {**policy.wire(), "changed": changed}, changed

    def start(self, run: AgentRun, expected_revision: int, execution: RunExecution | None) -> bool:
        """按配置版本接纳精确实例。启动失败时撤销此次接纳。"""
        if type(expected_revision) is not int:
            raise CoreError("INVALID_ARGUMENT", "Agent 启动需要配置修订")
        if execution is not None and self.scheduler is None:
            raise CoreError("AGENT_UNAVAILABLE", "没有可用的 Agent 调度器")
        current = self._core.agents.get(run.agent_id)
        self._core.agents.attach_run(
            run.agent_id, run.instance_id, expected_revision=expected_revision
        )
        if current.instance_id == run.instance_id:
            return False
        if self.scheduler is not None and execution is not None:
            try:
                self.scheduler.start(run, execution)
            except Exception:
                self._core.agents.detach_run(run)
                raise
        return True

    async def stop(self, run: AgentRun) -> bool:
        """只撤回原实例，旧停止命令不能中断新实例。"""
        changed = self._core.agents.detach_run(run)
        if changed and self.scheduler is not None:
            await self.scheduler.stop(run)
        return changed
