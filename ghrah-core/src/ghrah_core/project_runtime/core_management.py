"""通过受管进程发布 Core Ability Scheme 和管理构件。"""

import asyncio
import os
from pathlib import Path

import httpx2 as httpx
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolHandler, ToolRef
from ghrah.agents.execution_policy import MAX_TURN_SLOTS, SlotLimits
from ghrah.agents.managed_effects import DIRECTED_SEND
from ghrah.agents.management import AgentManagement
from ghrah.agents.scheduler import AgentScheduler
from ghrah.core import Core, open_core
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_archive_maintenance import archive_maintenance
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.mapping import MappingWindow
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from ghrah_core.ability_management.service import SCHEME as ABILITY_SCHEME
from ghrah_core.ability_management.service import AbilityManagement
from ghrah_core.agent_management import ACTIONS as MANAGEMENT_ACTIONS
from ghrah_core.agent_management import CONTROL, AgentAdmissions, AgentProvider
from ghrah_core.executor_registry import EXECUTOR_CONTROL, ExecutorRegistry
from ghrah_core.message_management import ACTIONS as MESSAGE_ACTIONS
from ghrah_core.message_management import COMMIT, MessageProvider
from ghrah_core.model import ChatModel

from . import room_model_assets
from .contracts import SUBJECT_PRINCIPAL
from .core_actions import CoreActions
from .manager_contract import ABILITY_WRITES
from .model_contract import INPUT_ACTION
from .model_inputs import ProjectModelInputs
from .project_agents import ACTIONS as AGENT_ACTIONS
from .project_agents import ProjectAgents
from .project_execution import ProjectExecution
from .project_message_tool import DirectedMessageTool
from .room_messages import ACTIONS as ROOM_ACTIONS
from .room_messages import RoomMessages
from .workspace_publication import workspace_definitions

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


async def run() -> None:
    """启动 Core 管理宿主，独占打开全部 Core 领域使用的数据库。"""
    async with (
        connect_worker(accept_shared_mapping=os.getenv("GHRAH_SHARED_MAPPING") == "1") as worker,
        httpx.AsyncClient(timeout=30, trust_env=False) as client,
        asyncio.TaskGroup() as tasks,
    ):
        config = worker.configuration
        publish_action = "publish_ui" if "observer_publication" in config else "publish"
        service = config["service_id"]
        identities = StaticIdentityConfig.from_dict(config["identities"])
        database = Path(config["data_dir"]).resolve() / "core.sqlite3"
        with open_core(database) as core:
            publishers = dict(config.get("executors", {}))
            if host := config.get("workspace_tool_host"):
                if host in publishers:
                    raise ValueError("Workspace 执行器发布者重复配置")
                publishers.update(
                    workspace_definitions(host, Path(config["workspace_ability_root"]))
                )
            registry = ExecutorRegistry(worker.caller, core.abilities.component_tools, publishers)
            directed = DirectedMessageTool(core, worker.caller)

            def builtin_handlers(
                runtime: Core, library: AbilityLibrary
            ) -> dict[ToolRef, ToolHandler]:
                return {**core_tools(runtime, library), DIRECTED_SEND: directed.send}

            abilities = AbilityManagement(core, config, builtin_handlers)
            messages = MessageProvider(core)
            room_messages = RoomMessages(core)
            assets = room_model_assets.RoomModelAssets(core, worker.caller)
            model_inputs = ProjectModelInputs(core)
            limits = SlotLimits(
                default=config.get("turn_slots", 1),
                maximum=config.get("max_turn_slots", MAX_TURN_SLOTS),
            )
            scheduler = AgentScheduler(core, tasks, limits)
            management = AgentManagement(core, abilities.library, scheduler)
            agents = ProjectAgents(
                core, abilities.library, abilities=abilities.api, scheduler=scheduler
            )
            execution = ProjectExecution(core, worker.caller, assets, model_inputs)
            admissions = AgentAdmissions(core, management, SUBJECT_PRINCIPAL, execution.project_run)
            model_name = config.get("model_name")
            model = (
                ChatModel(client, config["model_url"], model_name)
                if config.get("model_url")
                else None
            )
            agent_provider = AgentProvider(core, management, model, model_name)
            actions = CoreActions(
                caller=worker.caller,
                abilities=abilities,
                messages=messages,
                room_messages=room_messages,
                assets=assets,
                agents=agents,
                agent_provider=agent_provider,
                admissions=admissions,
                registry=registry,
                identities=identities,
                config=config,
                service=service,
                publish_action=publish_action,
                subject_principal=SUBJECT_PRINCIPAL,
                writes=ABILITY_WRITES,
            )
            expected_actions = {
                publish_action if action == "publish" else action
                for spec in SCHEMES
                for action in spec["actions"]
            }
            if set(actions.routes) | {INPUT_ACTION} != expected_actions:
                raise RuntimeError("Core 动作路由表与 Scheme 声明不一致")

            def open_resource(context: ProviderContext, path: str) -> dict:
                scheme = provider.bound[context.scheme_id]
                if path != "/" or scheme["name"] == "lifecycle":
                    raise ProviderFault("NOT_FOUND", "Core 资源不存在", effect="NO_EFFECT")
                try:
                    grant = identities.grant(context.principal, "system", service)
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

            async def invoke(
                context: ProviderContext, action: str, arguments: dict
            ) -> ProviderResult:
                return await actions.invoke(context, action, arguments)

            def map_input(
                context: ProviderContext,
                action: str,
                arguments: object,
                offset: int,
                target: memoryview,
            ) -> MappingWindow:
                if action != INPUT_ACTION or context.provider_object_id != "agent":
                    raise ProviderFault(
                        "NOT_SUPPORTED", "该 Core 资源不提供映射", effect="NO_EFFECT"
                    )
                try:
                    return model_inputs.publish(context, arguments, offset, target)
                except CoreError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc

            provider = Provider(
                worker.endpoint,
                worker.enrollment,
                [
                    {
                        **spec,
                        "actions": [
                            publish_action if action == "publish" else action
                            for action in spec["actions"]
                        ],
                    }
                    for spec in SCHEMES
                ],
                open_handler=open_resource,
                invoke_handler=invoke,
                map_handler=map_input,
                mapping_actions={"agent": [INPUT_ACTION]},
            )

            async def maintain_human_inputs() -> None:
                while True:
                    await asyncio.sleep(1)
                    core.messages.human_inputs.maintain()

            expiry = tasks.create_task(maintain_human_inputs())
            try:
                async with archive_maintenance(database, config.get("action_chain_archive")):
                    await provider.serve()
            finally:
                expiry.cancel()
                await asyncio.gather(expiry, return_exceptions=True)
                await scheduler.close()
                abilities.close()


if __name__ == "__main__":
    asyncio.run(run())
