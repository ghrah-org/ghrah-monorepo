"""通过受管进程发布 Core Ability Scheme 和管理构件。"""

import asyncio
import sqlite3
from pathlib import Path

from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolHandler, ToolRef
from ghrah.agents.execution_policy import MAX_TURN_SLOTS
from ghrah.agents.managed_effects import DIRECTED_SEND
from ghrah.core import Core, open_core
from ghrah.errors import CoreError
from ghrah_core.executor_registry import ACTION as REGISTER_EXECUTOR
from ghrah_core.executor_registry import ExecutorRegistry
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from ..agent_deletion import CORE_RETIRE
from ..agent_messages import CORE_MANAGED_SEND
from ..workspace_tools import workspace_definitions
from . import room_model_assets
from .ability_api import AbilityApi
from .ability_import import IMPORT_ACTIONS, IMPORT_MAX_BYTES, AbilityImport
from .ability_settings import mcp_tools
from .project_agents import ACTIONS as AGENT_ACTIONS
from .project_agents import ProjectAgents
from .project_execution import ProjectExecution
from .project_message_tool import DirectedMessageTool
from .room_messages import ACTIONS as ROOM_ACTIONS
from .room_messages import CONTRACT as ROOM_CONTRACT
from .room_messages import SCHEME as ROOM_SCHEME
from .room_messages import RoomMessages
from .workspace import workspace_client

MOUNT = "/scheme/ability/default"
_SUBJECT = Subject("ghrah", "subject", "service").ref
HTTP_ROOT = "/api/core/ability"
ACTIONS = [
    "catalog_list",
    "catalog_groups",
    "catalog_member",
    "catalog_profile",
    "catalog_reload",
    "agent_list",
    "ability_inspect",
    "ability_grant",
    "ability_revoke",
    "ability_bind",
    "ability_unbind",
    *IMPORT_ACTIONS,
]
SCHEMES = [
    {"name": "ability", "contract": "ghrah.abilities/v1", "actions": ACTIONS},
    {"name": "executors", "contract": "ghrah.core.executors/v1", "actions": [REGISTER_EXECUTOR]},
    {
        "name": ROOM_SCHEME,
        "contract": ROOM_CONTRACT,
        "actions": [*ROOM_ACTIONS, room_model_assets.ACTION],
    },
    {
        "name": "project-agents",
        "contract": "ghrah.project-core-agents/v1",
        "actions": list(AGENT_ACTIONS),
    },
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish", "admit", "withdraw", "admit_executor", "withdraw_executor"],
    },
]


async def run() -> None:
    """启动 Core 管理宿主，独占打开全部 Core 领域使用的数据库。"""
    async with connect_worker() as worker, asyncio.TaskGroup() as tasks:
        config = worker.configuration
        publish_action = "publish_ui" if "observer_publication" in config else "publish"
        service = config["service_id"]
        identities = StaticIdentityConfig.from_dict(config["identities"])
        install_root = config.get("ability_install_root")
        if install_root is not None and (not isinstance(install_root, str) or not install_root):
            raise ValueError("ability_install_root 必须是非空目录路径")
        with open_core(Path(config["data_dir"]) / "core.sqlite3") as core:
            workspace = workspace_client(config, worker.caller)
            mcp = mcp_tools(config)
            registry = ExecutorRegistry(
                worker.caller,
                core.abilities.component_tools,
                workspace_definitions(config.get("workspace_tool_host")),
            )
            directed = DirectedMessageTool(core, worker.caller)

            def builtin_handlers(
                runtime: Core, library: AbilityLibrary
            ) -> dict[ToolRef, ToolHandler]:
                return {**core_tools(runtime, library), DIRECTED_SEND: directed.send}

            library = AbilityLibrary(
                core,
                Path(install_root) if install_root else None,
                builtin_handlers,
                mcp=mcp,
            )
            api = AbilityApi(core, library)
            room_messages = RoomMessages(core)
            assets = room_model_assets.RoomModelAssets(core, worker.caller)
            execution = ProjectExecution(
                core,
                worker.caller,
                tasks,
                assets,
                slots=config.get("turn_slots", 1),
                max_slots=config.get("max_turn_slots", MAX_TURN_SLOTS),
            )
            agents = ProjectAgents(core, library, workspace, execution, abilities=api)
            importer = AbilityImport(
                core,
                library,
                Path(install_root) if install_root else None,
                Path(config["data_dir"]),
                mcp,
            )

            def open_resource(context: ProviderContext, path: str) -> dict:
                scheme = provider.bound[context.scheme_id]
                if path != "/" or scheme["name"] == "lifecycle":
                    raise ProviderFault("NOT_FOUND", "Ability 资源不存在", effect="NO_EFFECT")
                try:
                    grant = identities.grant(context.principal, "system", service)
                except ValueError as exc:
                    raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
                actions = sorted(set(scheme["actions"]) & set(grant["allowed_actions"]))
                if context.principal != _SUBJECT:
                    actions = [
                        action
                        for action in actions
                        if action not in (CORE_MANAGED_SEND, CORE_RETIRE)
                    ]
                if not actions:
                    raise ProviderFault(
                        "ACCESS_DENIED", "缺少 Ability 动作许可", effect="NO_EFFECT"
                    )
                return {
                    "result": "opened",
                    "provider_object_id": scheme["name"],
                    "actions": actions,
                    "grant": {**grant, "allowed_actions": actions},
                }

            async def invoke(
                context: ProviderContext, action: str, arguments: dict
            ) -> ProviderResult:
                if action == publish_action:
                    if context.principal != config["administrator"]:
                        raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                    if action == "publish_ui":
                        from ghrah_observer_backend.publication import publish_ui

                        return await publish_ui(worker.caller, config, arguments)
                    if not config.get("publish_web", False):
                        return ProviderResult({"published": False}, "NO_EFFECT")
                    handle = await worker.caller.open("/observer", actions=["register"])
                    try:
                        await worker.caller.call(
                            handle,
                            "register",
                            {
                                "component": service,
                                "target": MOUNT,
                                "node": "core.ability-management",
                                "module": "ability.js",
                                "routes": [
                                    {
                                        "method": "POST",
                                        "path": f"{HTTP_ROOT}/{name.replace('_', '-')}",
                                        "action": name,
                                    }
                                    for name in ACTIONS
                                    if name != "catalog_list" and not name.startswith("import_")
                                ]
                                + (
                                    [
                                        {
                                            "method": "POST",
                                            "path": f"{HTTP_ROOT}/catalog-import",
                                            "action": "import_begin",
                                            "upload": {
                                                "append": "import_append",
                                                "finish": "import_finish",
                                                "abort": "import_abort",
                                                "max_bytes": IMPORT_MAX_BYTES,
                                            },
                                        }
                                    ]
                                    if install_root
                                    else []
                                ),
                            },
                        )
                    finally:
                        await worker.caller.close(handle)
                    return ProviderResult({"published": True}, "EFFECT_OCCURRED")
                try:
                    if action == REGISTER_EXECUTOR:
                        return ProviderResult(
                            {"changed": await registry.register(context, arguments)}, "NO_EFFECT"
                        )
                    if action in ("admit_executor", "withdraw_executor"):
                        if context.principal != config["administrator"]:
                            raise CoreError("ACCESS_DENIED", "需要系统管理权限")
                        return ProviderResult(
                            {"changed": registry.lifecycle(action, arguments)}, "NO_EFFECT"
                        )
                    if action in ("admit", "withdraw"):
                        if context.principal != config["administrator"]:
                            raise ProviderFault(
                                "ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT"
                            )
                        return await (agents.admit if action == "admit" else agents.withdraw)(
                            arguments
                        )
                    if action == room_model_assets.ACTION:
                        return await assets.read(context.caller_domain_id, arguments)
                    if action in ROOM_ACTIONS:
                        return room_messages.invoke(action, arguments)
                    if action in AGENT_ACTIONS:
                        return agents.invoke(action, arguments)
                    if action in IMPORT_ACTIONS:
                        return await importer.invoke(context.caller_domain_id, action, arguments)
                    return api.invoke(action, arguments)
                except CoreError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except sqlite3.Error as exc:
                    raise ProviderFault("STORAGE_UNAVAILABLE", "能力数据暂不可用") from exc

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
            )

            async def maintain_human_inputs() -> None:
                while True:
                    await asyncio.sleep(1)
                    core.messages.human_inputs.maintain()

            expiry = tasks.create_task(maintain_human_inputs())
            try:
                await provider.serve()
            finally:
                expiry.cancel()
                await asyncio.gather(expiry, return_exceptions=True)
                await execution.close()
                importer.close()
                library.close()


if __name__ == "__main__":
    asyncio.run(run())
