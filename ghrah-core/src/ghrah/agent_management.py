"""通过 Kernel 的可信调用身份管理普通 Agent。"""

from collections.abc import Callable
from dataclasses import dataclass

from ghrah.adapters.agents import AgentCommandAdapter
from ghrah.adapters.agents.management import ManagedAgentAdapter
from ghrah.entity import CallContext
from ghrah.entity.agent import AgentCaller
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.service.history import HistoryQueries
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.agents.service.scheduler import RunExecution
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from ghrah.routing import Dispatcher, build_routes
from ghrah.routing.facades.agent import AgentFacade
from ghrah.service.agents.management import (
    HISTORY_FRAGMENT_SIZE as HISTORY_FRAGMENT_SIZE,
)
from ghrah.service.agents.management import (
    HISTORY_INLINE_LIMIT as HISTORY_INLINE_LIMIT,
)
from ghrah.service.agents.management import (
    ManagedAgentService,
)
from ghrah_kernel.provider import ProviderResult

from .independent_ask import IndependentAsk
from .model import ChatModel

HISTORY_HANDLERS = {
    "agent_history_events": HistoryQueries.events,
    "agent_history_state": HistoryQueries.state,
    "agent_history_turn": HistoryQueries.turn,
    "agent_history_iteration": HistoryQueries.iteration,
}
HISTORY = tuple(HISTORY_HANDLERS)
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


@dataclass(frozen=True, slots=True, kw_only=True)
class _ManagementCall(CallContext):
    """进程内兼容入口由调用者显式提交已核定的权限。"""

    permissions: frozenset[str]

    def caller(self) -> AgentCaller:
        """只转交可信上下文，忽略业务载荷。"""
        return AgentCaller(self.principal, self.permissions, self.caller_domain_id)


class AgentProvider:
    """为旧调用者复用普通管理的动作契约和应用服务。"""

    def __init__(
        self,
        core: Core,
        management: AgentManagement,
        model: ChatModel | None,
        model_name: str | None,
        *,
        ask: IndependentAsk | None = None,
    ) -> None:
        managed = ManagedAgentService(
            ManagedAgentAdapter(
                core, management, model, model_name, channel=ask.channel if ask else None
            ),
            AgentCommandAdapter(core, management.scheduler),
        )

        facade = AgentFacade(
            caller=_ManagementCall.caller, administrator="", managed_agents=managed, admissions=None
        )
        self._dispatcher = Dispatcher(
            build_routes(row for row in facade.routes() if row.action.value in ACTIONS)
        )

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
        context = _ManagementCall(
            principal,
            "",
            caller_domain_id,
            None,
            "agent",
            "agent",
            permissions=frozenset(permissions),
        )
        result = await self._dispatcher.dispatch(action, context, arguments)
        return ProviderResult(result.value.as_wire(), result.effect)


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
        if None in arguments.values() or arguments.keys() != {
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
