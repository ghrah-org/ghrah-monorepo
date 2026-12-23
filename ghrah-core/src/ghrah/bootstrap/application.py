"""装配并运行 Core 管理宿主；只有这里知道完整对象图和进程入口。"""

import asyncio
import logging
import os
from pathlib import Path

import httpx2 as httpx
from ghrah.ability_authority import AbilityAuthority
from ghrah.ability_management.service import SCHEME as ABILITY_SCHEME
from ghrah.ability_management.service import AbilityManagement
from ghrah.adapters.agents import AgentChainQueryAdapter
from ghrah.adapters.kernel.model_inputs import ProjectModelInputs
from ghrah.adapters.model import ChatModel
from ghrah.agent_management import ACTIONS as MANAGEMENT_ACTIONS
from ghrah.agent_management import (
    CONTROL,
    AgentAdmissions,
    AgentProvider,
)
from ghrah.bootstrap.composition import build_dispatcher
from ghrah.bootstrap.message_provider import MessageProvider
from ghrah.bootstrap.provider_host import CoreProviderHost
from ghrah.bootstrap.room_provider import RoomProvider
from ghrah.bootstrap.validation import (
    load_manifest,
    validate_contract,
)
from ghrah.builtin_abilities import core_tools
from ghrah.builtin_abilities.project_message import DirectedMessageTool
from ghrah.entity.messages import ACTIONS as MESSAGE_ACTIONS
from ghrah.entity.messages import COMMIT, ROOM_ACTIONS
from ghrah.executor_registry import (
    EXECUTOR_CONTROL,
    ExecutorRegistry,
)
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import (
    ToolHandler,
    ToolRef,
)
from ghrah.legacy.agents.entity.execution_policy import (
    MAX_TURN_SLOTS,
    SlotLimits,
)
from ghrah.legacy.agents.entity.managed_effects import DIRECTED_SEND
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.agents.service.scheduler import AgentScheduler
from ghrah.legacy.core import (
    Core,
    open_core,
)
from ghrah.legacy.persistence.action_chain_archive_maintenance import archive_maintenance
from ghrah.logging_format import CoreLogFormatter
from ghrah.project_runtime import room_model_assets
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.model_contract import INPUT_ACTION
from ghrah.project_runtime.project_agents import ACTIONS as AGENT_ACTIONS
from ghrah.project_runtime.project_agents import ProjectAgents
from ghrah.project_runtime.project_execution import ProjectExecution
from ghrah.project_runtime.workspace_publication import workspace_definitions
from ghrah.service.agents import AgentChainQueryService
from ghrah.service.messages import MessageService
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault
from ghrah_kernel.worker import connect_worker


def _configure_core_logging(data_dir: Path) -> None:
    """将 Core 受管宿主日志追加到持久文件并同步输出到会话标准错误流。

    ``GHRAH_CORE_LOG`` 可覆盖日志文件路径；未设置时写入实例数据目录的
    ``core.log``，与 ``core.sqlite3`` 同目录。文件日志保留时间、级别、来源与
    纯文本主题；终端为主题标签着色加粗，设置 ``NO_COLOR`` 可关闭颜色。
    """
    target = Path(os.environ.get("GHRAH_CORE_LOG") or data_dir / "core.log")
    target.parent.mkdir(parents=True, exist_ok=True)
    fmt = "%(asctime)s %(levelname)s %(name)s %(message)s"
    handler = logging.FileHandler(target, encoding="utf-8")
    handler.setFormatter(CoreLogFormatter(color=False, fmt=fmt))
    stream = logging.StreamHandler()
    stream.setFormatter(CoreLogFormatter(color=not os.environ.get("NO_COLOR"), fmt=fmt))
    logging.basicConfig(level=logging.INFO, handlers=[handler, stream])


_SUBJECT_ACTIONS = (set(AGENT_ACTIONS) - {"project_agent_model"}) | set(ROOM_ACTIONS) | {COMMIT}
SCHEMES = [
    ABILITY_SCHEME,
    {
        "name": "message",
        "contract": "ghrah.core.message/v1",
        "actions": [*MESSAGE_ACTIONS, *ROOM_ACTIONS, room_model_assets.ACTION],
    },
    {
        "name": "agent",
        "contract": "ghrah.core.agent/v1",
        "actions": [*MANAGEMENT_ACTIONS, *CONTROL, *AGENT_ACTIONS, INPUT_ACTION],
    },
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish"],
    },
]


class CoreApplication:
    """持有一个管理宿主进程内的全部对象，并按启动顺序关闭它们。"""

    def __init__(
        self,
        *,
        worker,
        client: httpx.AsyncClient,
        tasks: asyncio.TaskGroup,
        core: Core,
        config: dict,
        publish_action: str,
    ) -> None:
        self._worker = worker
        self._client = client
        self._tasks = tasks
        self._core = core
        self._config = config
        self._service = config["service_id"]
        self._identities = StaticIdentityConfig.from_dict(config["identities"])
        self._publish_action = publish_action
        self._build()

    def _build(self) -> None:
        core, config, worker = self._core, self._config, self._worker
        publishers = dict(config.get("executors", {}))
        if host := config.get("workspace_tool_host"):
            if host in publishers:
                raise ValueError("Workspace 执行器发布者重复配置")
            publishers.update(workspace_definitions(host, Path(config["workspace_ability_root"])))
        self.registry = ExecutorRegistry(worker.caller, core.abilities.component_tools, publishers)
        self.directed = DirectedMessageTool(core, worker.caller)

        def builtin_handlers(runtime: Core, library: AbilityLibrary) -> dict[ToolRef, ToolHandler]:
            return {**core_tools(runtime, library), DIRECTED_SEND: self.directed.send}

        self.abilities = AbilityManagement(core, config, builtin_handlers)
        self.authority = AbilityAuthority(
            str(Path(config["data_dir"]).resolve() / "ability_authority.sqlite3"),
            packages=self.abilities.library.captured_versions(),
            core_database=str(Path(config["data_dir"]).resolve() / "core.sqlite3"),
        )
        self.message_service = MessageService(core)
        self.messages = MessageProvider(core, self.message_service)
        self.room_messages = RoomProvider(core)
        self.assets = room_model_assets.RoomModelAssets(core, worker.caller)
        self.model_inputs = ProjectModelInputs(core)
        limits = SlotLimits(
            default=config.get("turn_slots", 1),
            maximum=config.get("max_turn_slots", MAX_TURN_SLOTS),
        )
        self.scheduler = AgentScheduler(core, self._tasks, limits)
        self.agent_queries = AgentChainQueryService(AgentChainQueryAdapter(core))
        management = AgentManagement(core, self.abilities.library, self.scheduler)
        self.agents = ProjectAgents(
            core,
            self.abilities.library,
            abilities=self.abilities.api,
            scheduler=self.scheduler,
            queries=self.agent_queries,
        )
        self.execution = ProjectExecution(core, worker.caller, self.assets, self.model_inputs)
        self.admissions = AgentAdmissions(
            core, management, SUBJECT_PRINCIPAL, self.execution.project_run
        )
        model_name = config.get("model_name")
        model = (
            ChatModel(self._client, config["model_url"], model_name)
            if config.get("model_url")
            else None
        )
        self.agent_provider = AgentProvider(core, management, model, model_name)
        self.dispatcher = build_dispatcher(
            caller=worker.caller,
            abilities=self.abilities,
            authority=self.authority,
            messages=self.message_service,
            room_messages=self.room_messages,
            assets=self.assets,
            agents=self.agents,
            agent_provider=self.agent_provider,
            admissions=self.admissions,
            registry=self.registry,
            identities=self._identities,
            config=config,
            service=self._service,
            model_inputs=self.model_inputs,
        )
        validate_contract(load_manifest(), SCHEMES, self.dispatcher.routes)
        self.host = CoreProviderHost(self.dispatcher, publish_action=self._publish_action)

    def open_resource(self, context: ProviderContext, path: str) -> dict:
        """为调用者打开 Core 资源，返回按许可裁剪后的可执行动作。"""
        scheme = self.provider.bound[context.scheme_id]
        if path != "/" or scheme["name"] == "lifecycle":
            raise ProviderFault("NOT_FOUND", "Core 资源不存在", effect="NO_EFFECT")
        try:
            grant = self._identities.grant(context.principal, "system", self._service)
        except ValueError as exc:
            raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
        actions = sorted(
            (set(scheme["actions"]) & set(grant["allowed_actions"])).difference(
                EXECUTOR_CONTROL, CONTROL
            )
        )
        if context.principal != SUBJECT_PRINCIPAL:
            actions = [action for action in actions if action not in _SUBJECT_ACTIONS]
        if not actions:
            raise ProviderFault("ACCESS_DENIED", "缺少 Core 动作许可", effect="NO_EFFECT")
        return {
            "result": "opened",
            "provider_object_id": scheme["name"],
            "actions": actions,
            "grant": {**grant, "allowed_actions": actions},
        }

    async def _maintain_human_inputs(self) -> None:
        while True:
            await asyncio.sleep(1)
            self._core.messages.human_inputs.maintain()

    async def serve(self) -> None:
        """登记 Provider 并持续服务，直到退出；关闭时停止调度和后台任务。"""
        self.provider = Provider(
            self._worker.endpoint,
            self._worker.enrollment,
            self.host.provider_schemes(SCHEMES),
            open_handler=self.open_resource,
            invoke_handler=self.host.invoke,
            map_handler=self.host.map_input,
            mapping_actions={"agent": [INPUT_ACTION]},
        )
        expiry = self._tasks.create_task(self._maintain_human_inputs())
        database = Path(self._config["data_dir"]).resolve() / "core.sqlite3"
        try:
            async with archive_maintenance(database, self._config.get("action_chain_archive")):
                await self.provider.serve()
        finally:
            expiry.cancel()
            await asyncio.gather(expiry, return_exceptions=True)
            await self.scheduler.close()
            self.authority.close()
            self.abilities.close()


async def run() -> None:
    """启动 Core 管理宿主，独占打开并持有全部 Core 领域使用的数据库。"""
    async with (
        connect_worker(accept_shared_mapping=os.getenv("GHRAH_SHARED_MAPPING") == "1") as worker,
        httpx.AsyncClient(timeout=30, trust_env=False) as client,
        asyncio.TaskGroup() as tasks,
    ):
        config = worker.configuration
        publish_action = "publish_ui" if "observer_publication" in config else "publish"
        database = Path(config["data_dir"]).resolve() / "core.sqlite3"
        _configure_core_logging(database.parent)
        with open_core(database) as core:
            application = CoreApplication(
                worker=worker,
                client=client,
                tasks=tasks,
                core=core,
                config=config,
                publish_action=publish_action,
            )
            await application.serve()


if __name__ == "__main__":
    asyncio.run(run())
