"""通过 Kernel 的可信调用身份管理普通 Agent。"""

import json
from collections.abc import Callable
from dataclasses import asdict
from functools import partial
from inspect import signature
from typing import Literal

from ghrah.agents.action_chain import init_id
from ghrah.agents.directory import AgentRun
from ghrah.agents.history import HistoryQueries
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.management import AgentManagement, turn_status
from ghrah.agents.scheduler import RunExecution
from ghrah.communication.records import BranchTarget, TurnControlCommand
from ghrah.communication.turn_control import ControlAction
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import identifier
from ghrah_kernel.provider import ProviderResult

from .independent_ask import IndependentAsk
from .message_management import turn_data
from .model import ChatExecution, ChatModel

HISTORY_HANDLERS = {
    "agent_history_events": HistoryQueries.events,
    "agent_history_state": HistoryQueries.state,
    "agent_history_turn": HistoryQueries.turn,
    "agent_history_iteration": HistoryQueries.iteration,
}
HISTORY = tuple(HISTORY_HANDLERS)
HISTORY_FRAGMENT_SIZE = 16_000
HISTORY_INLINE_LIMIT = 32_000
TURN_CONTROLS = {
    "agent_turn_pause": "pause",
    "agent_turn_resume": "resume",
    "agent_turn_abort": "abort",
}
ACTIONS = (
    "agent_create",
    "agent_creation_get",
    "agent_get",
    "agent_configure",
    "agent_execution_configure",
    *HISTORY,
    "agent_branch_create",
    "agent_branch_configuration",
    "agent_branch_configure",
    "agent_start",
    "agent_stop",
    "agent_retire",
    *TURN_CONTROLS,
    "agent_turn_completion",
)
CONTROL = ("admit", "withdraw")


def _history_page(view: dict, offset: int) -> dict:
    # 长输入按 JSON 字符分页，避免隐式裁剪或超过 Kernel 单次载荷。
    content = json.dumps(view, ensure_ascii=True, allow_nan=False, sort_keys=True)
    if offset == 0 and len(content) <= HISTORY_INLINE_LIMIT:
        return view
    if offset >= len(content) or offset % HISTORY_FRAGMENT_SIZE:
        raise CoreError("INVALID_ARGUMENT", "历史正文偏移无效")
    end = offset + HISTORY_FRAGMENT_SIZE
    return {
        "through": view["through"],
        "offset": offset,
        "json_fragment": content[offset:end],
        "next_offset": end if end < len(content) else None,
    }


class AgentProvider:
    """管理动作限定于创建者，轮次完成动作限定于受托的当前工具。"""

    def __init__(
        self,
        core: Core,
        management: AgentManagement,
        model: ChatModel | None,
        model_name: str | None,
        *,
        ask: IndependentAsk | None = None,
    ) -> None:
        self._core = core
        self._ask = ask
        self._management = management
        self._model = model
        self._model_name = model_name
        self._handlers = {
            "agent_get": self._get,
            **{
                name: getattr(core.history, method.__name__)
                for name, method in HISTORY_HANDLERS.items()
            },
            "agent_configure": self._configure,
            "agent_execution_configure": management.configure_execution,
            "agent_branch_create": core.contexts.create_branch,
            "agent_branch_configuration": self._branch_configuration,
            "agent_branch_configure": self._branch_configure,
            "agent_start": self._start,
            "agent_stop": self._stop,
            **{
                name: partial(self._control_turn, operation)
                for name, operation in TURN_CONTROLS.items()
            },
            "agent_retire": self._retire,
        }

    async def invoke(
        self,
        principal: str,
        action: str,
        arguments: dict,
        *,
        permissions: set[str],
        caller_domain_id: str | None = None,
    ) -> ProviderResult:
        """严格校验参数和归属，禁止从请求体指定主体。"""
        if not isinstance(arguments, dict):
            raise CoreError("INVALID_ARGUMENT", "Agent 请求参数无效")
        if action == "agent_creation_get":
            if action not in permissions:
                raise CoreError("ACCESS_DENIED", "缺少创建回执查询许可")
            if arguments.keys() != {"request_id"}:
                raise CoreError("INVALID_ARGUMENT", "查询仅接受创建编号")
            return ProviderResult(
                self._core.agents.creation_receipt(principal, arguments["request_id"]), "NO_EFFECT"
            )
        if action == "agent_turn_completion":
            if not caller_domain_id or action not in permissions:
                raise CoreError("ACCESS_DENIED", "缺少轮次完成动作许可或调用域")
            if arguments.keys() - {"address", "summary"} or not isinstance(
                arguments.get("address"), dict
            ):
                raise CoreError("INVALID_ARGUMENT", "需要受管调用地址和可选摘要")
            changed = self._core.agent_turn_completion(
                principal,
                caller_domain_id,
                ManagedCallAddress.decode(arguments["address"]),
                summary=arguments.get("summary"),
            )
            return ProviderResult({"accepted": True}, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
        if action in HISTORY:
            arguments = arguments.copy()
            offset = arguments.pop("offset", 0)
        create = action == "agent_create"
        handler = self._management.create if create else self._handlers[action]
        positional = (principal,) if create else ()
        try:
            signature(handler).bind(*positional, **arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Agent 请求参数无效") from exc
        if (
            create
            and (arguments.get("abilities") or arguments.get("visible_abilities"))
            and "ability_grant" not in permissions
        ):
            raise CoreError("ACCESS_DENIED", "初始授权与能力快照需要能力授予权限")
        if not create:
            self._core.agents.require_owner(principal, arguments["agent_id"])
        if action in HISTORY:
            if (
                type(offset) is not int
                or offset < 0
                or (offset and arguments.get("through") is None)
            ):
                raise CoreError("INVALID_ARGUMENT", "历史续页必须指定原提交位置和有效偏移")
            return ProviderResult(_history_page(handler(**arguments), offset), "NO_EFFECT")
        if action == "agent_stop":
            value, changed = await self._stop(**arguments)
        else:
            value, changed = handler(*positional, **arguments)
        if action == "agent_branch_create":
            value = {**value, "init_node_id": init_id(value["agent_id"]), "changed": changed}
        return ProviderResult(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")

    def _control_turn(
        self,
        action: Literal["pause", "resume", "abort"],
        /,
        *,
        agent_id: str,
        branch_id: str,
        turn_id: str | None = None,
        delivery_id: str | None = None,
        instance_id: str | None = None,
        generation: int = 0,
        request_id: str | None = None,
        mode: str | None = None,
    ) -> tuple[dict, bool]:
        """按原分支与投递控制轮次，保留仅指定分支时的暂停状态查询。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        if (
            action == "pause"
            and turn_id is delivery_id is instance_id is request_id is mode is None
            and type(generation) is int
            and generation == 0
        ):
            current = self._core.messages.branch_control_turn(BranchTarget(agent_id, branch_id))
            status = turn_status(current) if current else {"state": "idle"}
            return {**status, "changed": False}, False
        if not isinstance(turn_id, str) or not isinstance(delivery_id, str) or request_id is None:
            raise CoreError("INVALID_ARGUMENT", "轮次控制需要准确的轮次、投递和请求标识")
        if instance_id is not None:
            identifier(instance_id, "运行实例标识")
        operation: ControlAction
        if action == "pause":
            if mode not in ("soft", "hard"):
                raise CoreError("INVALID_ARGUMENT", "轮次暂停模式无效")
            operation = mode
        else:
            if mode is not None:
                raise CoreError("INVALID_ARGUMENT", "只有暂停动作接受暂停模式")
            operation = action
        command = TurnControlCommand(
            branch_id, turn_id, delivery_id, generation, request_id, instance_id
        )
        scheduler = self._management.scheduler
        control = scheduler.control if scheduler else self._core.messages.controls.request
        turn, changed = control(agent_id, command, operation)
        return {**turn_data(turn), "changed": changed}, changed

    def _get(self, *, agent_id: str) -> tuple[dict, bool]:
        state, active, suspended = self._management.status(agent_id)
        state.pop("template_id")
        return {
            **state,
            "retirement_state": self._core.agents.retirement_state(agent_id),
            "default_branch_id": self._core.messages.default_target(agent_id).branch_id,
            "active_turns": [turn_status(turn) for turn in active],
            "suspended_turns": [turn_status(turn) for turn in suspended],
        }, False

    def _configure(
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

    def _branch_configuration(self, *, agent_id: str, branch_id: str) -> tuple[dict, bool]:
        return self._core.contexts.configuration(agent_id, branch_id), False

    def _branch_configure(
        self,
        *,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
        expected_revision: str | None = None,
    ) -> tuple[dict, bool]:
        return self._core.contexts.configure(
            agent_id,
            branch_id,
            expected_head,
            configuration,
            request_id,
            expected_revision=expected_revision,
            tool_policy_editable=False,
        )

    def _start(
        self, *, agent_id: str, instance_id: str, expected_revision: int
    ) -> tuple[dict, bool]:
        agent = self._core.agents.get(agent_id)
        if self._model is None or agent.model_endpoint not in (None, self._model_name):
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "当前服务未配置该模型端点")
        run = AgentRun(agent_id, instance_id)
        channel = self._ask.channel(agent_id) if self._ask is not None else None
        changed = self._management.start(
            run, expected_revision, ChatExecution(self._core, self._model, human_input=channel)
        )
        return asdict(run), changed

    async def _stop(self, *, agent_id: str, instance_id: str) -> tuple[dict, bool]:
        identifier(instance_id, "实例标识")
        if self._core.agents.get(agent_id).instance_id not in (None, instance_id):
            raise CoreError("STALE_AGENT_RUN", "该实例已被替换")
        run = AgentRun(agent_id, instance_id)
        return asdict(run), await self._management.stop(run)

    def _retire(self, *, agent_id: str, finish: bool) -> tuple[dict, bool]:
        changed = self._core.agents.retire(agent_id, finish=finish)
        return {"changed": changed}, changed


class AgentAdmissions:
    """按 Init 确认的进程域管理由宿主启动的 Agent 实例。"""

    def __init__(
        self,
        core: Core,
        management: AgentManagement,
        owner: str,
        execution: Callable[[AgentRun, str, str], RunExecution],
    ) -> None:
        self._core = core
        self._management = management
        self._owner = owner
        self._execution = execution
        self._running: dict[str, AgentRun] = {}

    async def admit(self, arguments: dict) -> ProviderResult:
        """只接收运行身份、模型入口和版本，不接收宿主的业务归属。"""
        if "agent_id" not in arguments:
            return ProviderResult({}, "NO_EFFECT")
        if arguments.keys() != {
            "agent_id",
            "instance_id",
            "domain_id",
            "model_path",
            "config_revision",
        }:
            raise CoreError("INVALID_ARGUMENT", "实例接纳参数不完整或多余")
        agent, instance = arguments["agent_id"], arguments["instance_id"]
        identifier(instance, "实例标识")
        domain = arguments["domain_id"]
        model_path = arguments["model_path"]
        if model_path != f"/scheme/agent-model/{instance}":
            raise CoreError("INVALID_ARGUMENT", "模型入口与 Agent 运行实例不一致")
        self._core.agents.require_owner(self._owner, agent)
        run = AgentRun(agent, instance)
        if domain in self._running and self._running[domain] != run:
            raise CoreError("STALE_AGENT_RUN", "该运行域已经属于其他实例")
        if any(active == run and key != domain for key, active in self._running.items()):
            raise CoreError("STALE_AGENT_RUN", "该实例已经由其他运行域接纳")
        execution = self._execution(run, domain, model_path)
        changed = self._management.start(run, arguments["config_revision"], execution)
        self._running[domain] = run
        return ProviderResult(
            {"instance_id": run.instance_id}, "EFFECT_OCCURRED" if changed else "NO_EFFECT"
        )

    async def withdraw(self, arguments: dict) -> ProviderResult:
        """撤回运行实例并收束尚未完成的投递。"""
        domain = arguments["domain_id"]
        run = self._running.get(domain)
        if run is None:
            return ProviderResult({}, "NO_EFFECT")
        if (
            arguments.get("instance_id", run.instance_id) != run.instance_id
            or arguments.get("agent_id", run.agent_id) != run.agent_id
        ):
            raise CoreError("STALE_AGENT_RUN", "撤回目标与运行实例不一致")
        changed = await self._management.stop(run)
        self._running.pop(domain, None)
        return ProviderResult({}, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
