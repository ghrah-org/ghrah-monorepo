"""将普通 Agent 的读写、运行实例与完成回调连接到现有领域对象。"""

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from ghrah.adapters.model import ChatExecution, ChatModel
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.service.management import AgentManagement, turn_status
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier


class ManagedAgentAdapter:
    """持有普通管理服务需要的领域资源与模型端点。"""

    def __init__(
        self,
        core: Core,
        management: AgentManagement,
        model: ChatModel | None,
        model_name: str | None,
        *,
        channel: Callable[[str], Any] | None = None,
    ) -> None:
        self._core = core
        self._channel = channel
        self._management = management
        self._model = model
        self._model_name = model_name

    def creation_receipt(self, principal: str, request_id: str) -> dict:
        """读取指定主体的创建回执与退役状态。"""
        return self._core.agents.creation_receipt(principal, request_id)

    def require_owner(self, principal: str, agent_id: str) -> None:
        """核对持久身份的创建主体。"""
        self._core.agents.require_owner(principal, agent_id)

    def create(self, principal: str, /, **arguments: Any) -> tuple[dict, bool]:
        """原子提交身份、初始成员及创建回执。"""
        return self._management.create(principal, **arguments)

    def execution_configure(self, **arguments: Any) -> tuple[dict, bool]:
        """更新执行槽位。"""
        return self._management.configure_execution(**arguments)

    def turn_completion(
        self, principal: str, domain_id: str, address: dict, summary: str | None
    ) -> bool:
        """由领域核对当前调用地址并提交完成回执。"""
        return self._core.agent_turn_completion(
            principal, domain_id, ManagedCallAddress.decode(address), summary=summary
        )

    def history_events(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        return self._core.history.events(**arguments)

    def history_turn(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        return self._core.history.turn(**arguments)

    def history_iteration(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        return self._core.history.iteration(**arguments)

    def history_state(self, **arguments: Any) -> dict:
        """读取指定历史视图。"""
        return self._core.history.state(**arguments)

    def get(self, *, agent_id: str) -> tuple[dict, bool]:
        """读取运行状态和默认分支。"""
        state, active, suspended = self._management.status(agent_id)
        state.pop("template_id")
        return {
            **state,
            "retirement_state": self._core.agents.retirement_state(agent_id),
            "default_branch_id": self._core.messages.default_target(agent_id).branch_id,
            "active_turns": [turn_status(turn) for turn in active],
            "suspended_turns": [turn_status(turn) for turn in suspended],
        }, False

    def configure(
        self,
        *,
        agent_id: str,
        expected_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
        model_options: dict | None = None,
        max_iterations: int | None = None,
        communication_timeout: float | None = None,
    ) -> tuple[dict, bool]:
        """更新基础配置并隐藏内部模板。"""
        record = self._core.agents.update_config(
            agent_id,
            expected_revision=expected_revision,
            model_endpoint=model_endpoint,
            system_prompt=system_prompt,
            model_options=model_options,
            max_iterations=max_iterations,
            communication_timeout=communication_timeout,
        )
        value = asdict(record)
        value.pop("template_id")
        return value, True

    def branch_configuration(self, *, agent_id: str, branch_id: str) -> tuple[dict, bool]:
        """读取分支配置。"""
        return self._core.contexts.configuration(agent_id, branch_id), False

    def branch_configure(
        self,
        *,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
        expected_revision: str | None = None,
    ) -> tuple[dict, bool]:
        """按普通管理权限更新分支配置。"""
        return self._core.contexts.configure(
            agent_id,
            branch_id,
            expected_head,
            configuration,
            request_id,
            expected_revision=expected_revision,
            tool_policy_editable=False,
        )

    def start(
        self, *, agent_id: str, instance_id: str, expected_revision: int
    ) -> tuple[dict, bool]:
        """用当前模型和人工输入通道启动实例。"""
        agent = self._core.agents.get(agent_id)
        if self._model is None or agent.model_endpoint not in (None, self._model_name):
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "当前服务未配置该模型端点")
        run = AgentRun(agent_id, instance_id)
        channel = self._channel(agent_id) if self._channel is not None else None
        changed = self._management.start(
            run, expected_revision, ChatExecution(self._core, self._model, human_input=channel)
        )
        return asdict(run), changed

    async def stop(self, *, agent_id: str, instance_id: str) -> tuple[dict, bool]:
        """按运行实例标识停止调度。"""
        identifier(instance_id, "实例标识")
        if self._core.agents.get(agent_id).instance_id not in (None, instance_id):
            raise CoreError("STALE_AGENT_RUN", "该实例已被替换")
        run = AgentRun(agent_id, instance_id)
        return asdict(run), await self._management.stop(run)

    def retire(self, *, agent_id: str, finish: bool) -> tuple[dict, bool]:
        """提交退役状态。"""
        changed = self._core.agents.retire(agent_id, finish=finish)
        return {"changed": changed}, changed
