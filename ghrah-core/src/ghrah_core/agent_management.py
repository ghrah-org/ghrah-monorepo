"""通过 Kernel 的可信调用身份管理普通 Agent。"""

from collections.abc import Callable
from dataclasses import asdict
from inspect import signature

from ghrah.agents.action_chain import init_id
from ghrah.agents.directory import AgentRun
from ghrah.agents.management import AgentManagement, turn_status
from ghrah.agents.scheduler import RunExecution
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import identifier
from ghrah_kernel.provider import ProviderResult

from .model import ChatExecution, ChatModel

ACTIONS = (
    "agent_create",
    "agent_assembly_create",
    "agent_get",
    "agent_members",
    "agent_configure",
    "agent_execution_configure",
    "agent_branch_create",
    "agent_branch_configuration",
    "agent_branch_configure",
    "agent_start",
    "agent_stop",
    "agent_retire",
)
CONTROL = ("admit", "withdraw")


def _uses_initial_binding(entries: object) -> bool:
    """保守判断声明中是否有需要绑定权限的成员。"""
    if not isinstance(entries, list):
        return False
    for item in entries:
        if not isinstance(item, dict):
            continue
        axes = item.get("axes")
        if axes is None:
            return True
        if not isinstance(axes, dict):
            return True
        if axes.get("bind", axes.get("available", True)) is not False:
            return True
    return False


class AgentProvider:
    """通用入口只管理当前主体创建的 Agent，模型由部署方提供。"""

    def __init__(
        self,
        core: Core,
        management: AgentManagement,
        model: ChatModel | None,
        model_name: str | None,
    ) -> None:
        self._core = core
        self._management = management
        self._model = model
        self._model_name = model_name
        self._handlers = {
            "agent_get": self._get,
            "agent_members": management.members,
            "agent_configure": self._configure,
            "agent_execution_configure": management.configure_execution,
            "agent_branch_create": core.contexts.create_branch,
            "agent_branch_configuration": self._branch_configuration,
            "agent_branch_configure": self._branch_configure,
            "agent_start": self._start,
            "agent_stop": self._stop,
            "agent_retire": self._retire,
        }

    async def invoke(
        self, principal: str, action: str, arguments: dict, *, permissions: set[str]
    ) -> ProviderResult:
        """严格校验参数和归属，禁止从请求体指定主体。"""
        if not isinstance(arguments, dict):
            raise CoreError("INVALID_ARGUMENT", "Agent 请求参数无效")
        create = action == "agent_create"
        assemble = action == "agent_assembly_create"
        handler = (
            self._management.create
            if create
            else self._management.create_assembly
            if assemble
            else self._handlers[action]
        )
        positional = (principal,) if create or assemble else ()
        try:
            signature(handler).bind(*positional, **arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Agent 请求参数无效") from exc
        if create and (entries := arguments.get("abilities")):
            if "ability_grant" not in permissions:
                raise CoreError("ACCESS_DENIED", "初始授权需要能力授予权限")
            if (
                isinstance(entries, list)
                and any(
                    isinstance(item, dict) and item.get("default_binding") is not None
                    for item in entries
                )
                and "ability_bind" not in permissions
            ):
                raise CoreError("ACCESS_DENIED", "初始别名需要能力绑定权限")
        if assemble and (entries := arguments.get("members")):
            if "ability_grant" not in permissions:
                raise CoreError("ACCESS_DENIED", "初始授权需要能力授予权限")
            if _uses_initial_binding(entries) and "ability_bind" not in permissions:
                raise CoreError("ACCESS_DENIED", "初始工具绑定需要能力绑定权限")
        if not create and not assemble:
            self._core.agents.require_owner(principal, arguments["agent_id"])
        if action == "agent_stop":
            value, changed = await self._stop(**arguments)
        else:
            value, changed = handler(*positional, **arguments)
        if action == "agent_branch_create":
            value = {**value, "init_node_id": init_id(value["agent_id"]), "changed": changed}
        return ProviderResult(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")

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
        return self._core.contexts.configuration_snapshot(agent_id, branch_id), False

    def _branch_configure(
        self,
        *,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
    ) -> tuple[dict, bool]:
        return self._core.contexts.configure(
            agent_id,
            branch_id,
            expected_head,
            configuration,
            request_id,
            tool_policy_editable=False,
        )

    def _start(
        self, *, agent_id: str, instance_id: str, expected_revision: int
    ) -> tuple[dict, bool]:
        agent = self._core.agents.get(agent_id)
        if self._model is None or agent.model_endpoint not in (None, self._model_name):
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "当前服务未配置该模型端点")
        run = AgentRun(agent_id, instance_id)
        changed = self._management.start(
            run, expected_revision, ChatExecution(self._core, self._model)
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
