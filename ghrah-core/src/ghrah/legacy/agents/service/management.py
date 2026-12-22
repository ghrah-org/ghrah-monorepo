"""Agent 身份、配置和运行实例的通用管理。"""

from dataclasses import asdict
from functools import partial

from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.entity.creation_policy import CreationPolicy
from ghrah.legacy.agents.entity.directory import AgentRun, AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.service.instance_store import record_created_instance
from ghrah.legacy.agents.service.scheduler import AgentScheduler, RunExecution
from ghrah.legacy.communication.records import DeliveryView, TurnRecord
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import text_value


def turn_status(turn: DeliveryView) -> dict:
    """返回投递状态，只有已消费的触发投递可用于控制轮次。"""
    delivery = turn.delivery
    return {
        "turn_id": turn.turn_id,
        "delivery_id": delivery.delivery_id,
        "agent_id": delivery.agent_id,
        "branch_id": delivery.branch_id,
        "instance_id": delivery.instance_id,
        "generation": delivery.execution_generation,
        "purpose": delivery.purpose,
        "target_turn_id": delivery.target_turn_id,
        "iteration": delivery.iteration,
        "position": delivery.position,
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
        visible_abilities: list | None = None,
    ) -> tuple[dict, bool]:
        """将初始配置、能力快照与授予、默认绑定和创建回执一起提交。"""
        text_value(name, "Agent 名称", max_length=128)
        template = AgentTemplate(
            "default", model_endpoint, system_prompt, max_iterations, communication_timeout
        )
        options = ModelOptions.validate_wire({} if model_options is None else model_options)
        entries = [] if abilities is None else abilities
        policy = CreationPolicy.parse(entries)
        visible_policy = (
            policy
            if visible_abilities is None
            else CreationPolicy.parse(visible_abilities, validate_bindings=False)
        )
        visible_members = {item.ref: item.kind for item in visible_policy.members}
        for item in policy.members:
            if visible_members.get(item.ref) != item.kind:
                raise CoreError("INVALID_ARGUMENT", "绑定的能力成员必须包含在可见快照中")
        identity = [
            name,
            model_endpoint,
            system_prompt,
            max_iterations,
            float(communication_timeout),
            options.model_dump(exclude_none=True),
        ]
        if visible_abilities is not None:
            identity.append(
                {
                    "visible": [
                        [item.ref.package, item.ref.version, item.ref.member, item.kind]
                        for item in visible_policy.members
                    ]
                }
            )
        fingerprint = policy.fingerprint(identity)
        bindings = policy.bindings(completion=self._core.abilities.registry.permits_turn_completion)
        agent_id, changed = self._core.agents.create_once(
            principal=principal,
            request_id=request_id,
            fingerprint=fingerprint,
            name=name,
            template=template,
            model_options=options,
            validate_members=lambda: policy.require_members(self._library),
            snapshot=partial(
                record_created_instance,
                library=self._library,
                visible=visible_policy.tool_refs(),
                selected=policy.tool_refs(),
                bindings=bindings,
            ),
        )
        return {"agent_id": agent_id, "request_id": request_id}, changed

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
