"""启动 Subject Project Provider 并登记 Project 管理根构件。"""

import asyncio
import logging
import os
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import ExitStack

from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.manager_contract import (
    ABILITY_BIND,
    ABILITY_LIST,
    ABILITY_UPDATE_MEMBERS,
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
)
from ghrah.project_runtime.provider_calls import call_provider
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import DownloadSource, Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from . import agent_messages, appearance, room_attachments, room_chat, storage_settings
from .ability_choices import ACTION as ABILITY_CHOICES
from .ability_choices import RESOURCE as ABILITY_RESOURCE
from .ability_choices import read_choices
from .ability_hosts import PUBLISH as PUBLISH_TOOLS
from .ability_hosts import SCHEME as HOST_SCHEME
from .ability_hosts import SubjectHosts
from .agent_access import ACTION as RESOLVE_AGENT
from .agent_access import CONTRACT as AGENT_ACCESS_CONTRACT
from .agent_access import SCHEME as AGENT_ACCESS_SCHEME
from .agent_access import project_scope
from .agent_deletion import DELETE
from .agent_manager_contract import manager_browser_grants
from .agent_runtime.endpoint_options import endpoint_profile
from .config import SubjectConfig
from .project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from .project_agents import BASE_BROWSER_ACTIONS, TURN_ADMISSION
from .project_agents import USAGE as AGENT_USAGE
from .protocol import ACTIONS, BROWSER, MOUNT, WORKSPACE_CONFIG, ProjectProtocol
from .results import StorageError, SubjectError, Write
from .room_chat import ACTIONS as ROOM_CHAT_ACTIONS
from .room_members import ACTIONS as ROOM_MEMBER_ACTIONS
from .storage import open_database
from .template_options import ACTION as TEMPLATE_MEMBER_OPTIONS
from .template_options import read_member_options
from .template_protocol import ACTIONS as TEMPLATE_ACTIONS
from .template_protocol import CONTRACT as TEMPLATE_CONTRACT
from .template_protocol import RESOURCE as TEMPLATE_RESOURCE
from .template_protocol import TemplateProtocol, model_endpoint_names, template_route_path
from .template_store import Templates
from .workspace_effects import DEFAULT_TIMEOUT
from .workspace_tools import workspace_hosts
from .workspaces import WorkspacePathError

SCHEMES = [
    HOST_SCHEME,
    {
        "name": "project",
        "contract": "ghrah.projects/v1",
        "actions": [
            *ACTIONS,
            ABILITY_CHOICES,
            *TEMPLATE_ACTIONS,
            *WORKSPACE_CONFIG,
            *PROJECT_AGENT_ACTIONS,
            *ROOM_MEMBER_ACTIONS,
            *ROOM_CHAT_ACTIONS,
            *agent_messages.ACTIONS,
            *room_attachments.ACTIONS,
            storage_settings.ACTION,
            *appearance.ACTIONS,
        ],
    },
    {"name": "agent-templates", "contract": TEMPLATE_CONTRACT, "actions": list(TEMPLATE_ACTIONS)},
    {
        "name": AGENT_ACCESS_SCHEME,
        "contract": AGENT_ACCESS_CONTRACT,
        "actions": [RESOLVE_AGENT],
    },
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish", "admit", "withdraw", "check_agent_start", PUBLISH_TOOLS],
    },
]
NODE = "project.management"
HTTP_ROOT = "/api/subject/project"
LARGE_WRITES = (
    "project_agent_create",
    "project_agent_configure",
    BRANCH_CONFIGURE,
    ABILITY_UPDATE_MEMBERS,
)
TEMPLATE_WRITES = ("template_create", "template_update")
TEMPLATE_PAYLOADS = {
    **{name: ["request", "result"] for name in TEMPLATE_WRITES},
    "template_get": ["result"],
    "template_members": ["result"],
    TEMPLATE_MEMBER_OPTIONS: ["result"],
}
OBSERVER = Subject("ghrah", "observer", "service").ref


async def run(*, manage_hosts: Callable[[SubjectHosts], Awaitable[None]] | None = None) -> None:
    """在 Kernel 受管生命周期内开放 Project 与浏览器管理入口。"""
    async with connect_worker(
        accept_channels=True,
        accept_shared_mapping=True,
        rpc_payload_directions=("request", "result"),
    ) as worker:
        config = worker.configuration
        publish_action = "publish_ui" if "observer_publication" in config else "publish"
        observer = (config.get("observer_publication") or {}).get("target", "observer")
        observer_principal = Subject("ghrah", observer, "service").ref
        subject_config = SubjectConfig.from_env(config, os.environ)
        logging.basicConfig(level=subject_config.log_level)
        if "workspace_roots" in config:
            logging.getLogger(__name__).warning(
                "workspace_roots 已退役，目录关联按 Project 权限和保护路径判断。"
                "Agent 读写仍须显式授权。"
            )
        service = config["service_id"]
        ability_catalog = config.get("ability_catalog")
        if ability_catalog is not None and (
            not isinstance(ability_catalog, str) or not ability_catalog.startswith("/")
        ):
            raise ValueError("ability_catalog 必须是绝对 Scheme 路径")
        browser_actions = [*ACTIONS, ABILITY_CHOICES] if ability_catalog else list(ACTIONS)
        agent_routes = config.get("agent_control")
        agent_catalog = config.get("core_agent_catalog", "/scheme/agent/default")
        if agent_routes is not None:
            if (
                not isinstance(agent_routes, dict)
                or not isinstance(agent_catalog, str)
                or not agent_catalog.startswith("/")
            ):
                raise ValueError("Project Agent 控制通道或 Core Scheme 配置无效")
            browser_actions.extend((*BASE_BROWSER_ACTIONS, *ROOM_MEMBER_ACTIONS))
        template_management = config.get("template_management", False)
        if type(template_management) is not bool:
            raise ValueError("template_management 必须是布尔值")
        template_routes = TEMPLATE_ACTIONS if template_management else ()
        agentconf_catalog = config.get("agentconf_catalog")
        if agentconf_catalog is not None and (
            not isinstance(agentconf_catalog, str) or not agentconf_catalog.startswith("/")
        ):
            raise ValueError("agentconf_catalog 必须是绝对 Scheme 路径")
        agentconf_formats = config.get("agentconf_api_formats")
        if agentconf_formats is not None and (
            not isinstance(agentconf_formats, list)
            or not 1 <= len(agentconf_formats) <= 64
            or any(
                not isinstance(value, str) or not value.strip() or len(value) > 1024
                for value in agentconf_formats
            )
        ):
            raise ValueError("agentconf_api_formats 必须是非空接口格式列表")
        identities = StaticIdentityConfig.from_dict(config["identities"])
        try:
            observer_actions = identities.grant(observer_principal, "system", service)[
                "allowed_actions"
            ]
        except ValueError:
            observer_actions = []
        usage_enabled = bool(agent_routes) and AGENT_USAGE in observer_actions
        if usage_enabled:
            browser_actions.append(AGENT_USAGE)
        manager_actions, manager_flags = manager_browser_grants(
            bool(agent_routes), set(observer_actions)
        )
        browser_actions.extend(manager_actions)
        workspace_read, workspace_write = WORKSPACE_CONFIG
        workspace_access = None
        if agent_routes and workspace_read in observer_actions:
            browser_actions.append(workspace_read)
            workspace_access = "read"
            if workspace_write in observer_actions:
                browser_actions.append(workspace_write)
                workspace_access = "write"
        room_chat_enabled = config.get("room_chat", False)
        if type(room_chat_enabled) is not bool:
            raise ValueError("room_chat 必须是布尔值")
        required_chat = {room_chat.SEND, room_chat.READ}
        if room_chat_enabled and (not agent_routes or not required_chat <= set(observer_actions)):
            raise ValueError("启用 room_chat 需要项目 Agent 控制通道和 Observer 聊天动作许可")
        set_default = room_chat.SET_DEFAULT in observer_actions
        archive_history = room_chat_enabled and room_chat.ARCHIVE in observer_actions
        human_input_enabled = room_chat_enabled and room_chat.RESPOND in observer_actions
        chat_routes = (
            room_chat.browser_routes(
                set_default=set_default, archive=archive_history, human_input=human_input_enabled
            )
            if room_chat_enabled
            else []
        )
        chat_actions = [route["action"] for route in chat_routes]
        attachments_enabled = set(room_attachments.ACTIONS) <= set(observer_actions)
        attachment_actions = room_attachments.ACTIONS if attachments_enabled else ()
        attachment_routes = room_attachments.browser_routes() if attachments_enabled else []
        storage_enabled = storage_settings.ACTION in observer_actions
        storage_actions = (storage_settings.ACTION,) if storage_enabled else ()
        appearance_routes = appearance.browser_routes(observer_actions)
        published_actions = (
            *browser_actions,
            *template_routes,
            *attachment_actions,
            *chat_actions,
            *storage_actions,
            *(appearance.ACTIONS if appearance_routes else ()),
        )
        instance_storage = config.get("instance_storage", {})

        async def current_endpoint_profile(name: str) -> dict | None:
            if agentconf_catalog:
                try:
                    result = await call_provider(
                        worker.caller,
                        agentconf_catalog,
                        "model_endpoint_names",
                        {"name": name, "api_formats": agentconf_formats},
                        timeout_ms=1000,
                    )
                    return result.get("profile")
                except CoreError, OSError:
                    return None
            return await asyncio.to_thread(endpoint_profile, name, subject_config.agentconf_db_path)

        with open_database(subject_config.database) as db, ExitStack() as lifetime:
            protocol = ProjectProtocol(
                db,
                [
                    *map(str, subject_config.workspace_protected_roots),
                    *instance_storage.get("init_protected", []),
                ],
                shell_timeout=config.get("workspace_shell_timeout_seconds", DEFAULT_TIMEOUT),
                data_dir=subject_config.database.parent,
                project_data_root=subject_config.project_data_root,
                attachments_enabled=attachments_enabled,
                human_input_enabled=human_input_enabled,
                lookup_endpoint=current_endpoint_profile,
                agent_management=(worker.caller, agent_catalog, agent_routes)
                if agent_routes
                else None,
            )
            tools = workspace_hosts(
                worker.caller,
                protocol.workspace_effects,
                protocol.agent_access,
                config.get("executor_target"),
            )
            lifetime.callback(protocol.attachments.close)
            lifetime.callback(protocol.appearance.close)
            storage_report = (
                storage_settings.report(subject_config, config, os.environ, protocol.workspaces)
                if storage_enabled
                else None
            )
            templates = TemplateProtocol(
                Templates(db),
                subject_config.agentconf_db_path,
                agentconf_formats,
            )

            def open_resource(context: ProviderContext, path: str) -> dict:
                scheme = provider.bound[context.scheme_id]["name"]
                if (
                    scheme == HOST_SCHEME["name"]
                    and path == "/"
                    and tools.permits(context.principal)
                ):
                    resource = HOST_SCHEME["name"]
                elif scheme == "agent-templates" and path == "/":
                    resource = TEMPLATE_RESOURCE
                elif scheme in ("project", AGENT_ACCESS_SCHEME):
                    resource = path
                else:
                    raise ProviderFault("NOT_FOUND", "Subject 管理资源不存在", effect="NO_EFFECT")
                if resource == BROWSER and context.principal != observer_principal:
                    raise ProviderFault(
                        "ACCESS_DENIED", "浏览器入口仅供 Observer", effect="NO_EFFECT"
                    )
                try:
                    grant = identities.grant(context.principal, "system", service)
                except ValueError as exc:
                    raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
                try:
                    if scheme == HOST_SCHEME["name"]:
                        actions = sorted(
                            set(HOST_SCHEME["actions"]) & set(grant["allowed_actions"])
                        )
                    elif scheme == AGENT_ACCESS_SCHEME:
                        actions = (
                            [RESOLVE_AGENT] if RESOLVE_AGENT in grant["allowed_actions"] else []
                        )
                        if actions:
                            resource = project_scope(path)
                    elif path == ABILITY_RESOURCE and ability_catalog:
                        actions = [
                            action
                            for action in grant["allowed_actions"]
                            if action == ABILITY_CHOICES
                        ]
                    elif resource == TEMPLATE_RESOURCE:
                        actions = [
                            action
                            for action in TEMPLATE_ACTIONS
                            if action in grant["allowed_actions"]
                        ]
                    elif path == BROWSER:
                        actions = [
                            action
                            for action in grant["allowed_actions"]
                            if action in published_actions
                        ]
                    else:
                        allowed = [
                            action
                            for action in grant["allowed_actions"]
                            if action not in (agent_messages.MANAGED_SEND, TURN_ADMISSION)
                            or context.principal == agent_messages.CORE_PRINCIPAL
                        ]
                        actions = protocol.open(path, allowed)
                    if not actions:
                        raise SubjectError("ACCESS_DENIED", "调用者没有此资源的动作许可")
                except SubjectError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except StorageError as exc:
                    raise ProviderFault(
                        "STORAGE_UNAVAILABLE", str(exc), effect="NO_EFFECT"
                    ) from exc
                return {
                    "result": "opened",
                    "provider_object_id": resource,
                    "actions": actions,
                    "grant": {**grant, "allowed_actions": actions},
                }

            def can_bind_tools(context: ProviderContext) -> bool:
                grant = identities.grant(context.principal, "system", service)
                return ABILITY_BIND in grant["allowed_actions"]

            async def invoke(
                context: ProviderContext, action: str, arguments: dict
            ) -> ProviderResult:
                if action in HOST_SCHEME["actions"]:
                    try:
                        return await tools.invoke(context, action, arguments)
                    except (CoreError, SubjectError, ProviderFault) as exc:
                        if isinstance(exc, ProviderFault) and exc.effect != "NO_EFFECT":
                            raise
                        if isinstance(exc, CoreError) and exc.effect_unknown:
                            raise ProviderFault(exc.code, str(exc)) from exc
                        code = exc.code
                        if code in ("WORKSPACE_UNAVAILABLE", "STORAGE_UNAVAILABLE"):
                            code = "TOOL_UNAVAILABLE"
                        raise ProviderFault(code, str(exc), effect="NO_EFFECT") from exc
                if action == PUBLISH_TOOLS:
                    if context.principal != config["administrator"]:
                        raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                    return await tools.publish()
                if action in ("admit", "withdraw", "check_agent_start"):
                    if context.principal != config["administrator"]:
                        raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                    try:
                        if action == "check_agent_start":
                            return ProviderResult(
                                protocol.agent_access.check_start(arguments), "NO_EFFECT"
                            )
                        if action == "admit":
                            changed = protocol.agent_access.admit(arguments)
                            return ProviderResult({}, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
                        changed = protocol.agent_access.withdraw(arguments)
                    except SubjectError as exc:
                        raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                    workspace = await protocol.workspace_effects.withdraw(arguments)
                    return (
                        ProviderResult(workspace.value, "EFFECT_OCCURRED") if changed else workspace
                    )
                if action == publish_action:
                    if context.principal != config["administrator"]:
                        raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                    if action == "publish_ui":
                        from ghrah_observer_backend.publication import publish_ui

                        return await publish_ui(worker.caller, config, arguments)
                    handle = await worker.caller.open("/observer", actions=["register"])
                    try:
                        await worker.caller.call(
                            handle,
                            "register",
                            {
                                "component": service,
                                "target": MOUNT + BROWSER,
                                "node": NODE,
                                "module": "project.js",
                                "slots": ["project", "navigation", "room", "agent-manager"],
                                "routes": [
                                    {
                                        "method": "POST",
                                        "path": f"{HTTP_ROOT}/{name.replace('_', '-')}",
                                        "action": name,
                                        **(
                                            {"timeout_ms": 12000}
                                            if name in PROJECT_AGENT_ACTIONS
                                            else {}
                                        ),
                                        **(
                                            {"request_body_bytes": "rpc"}
                                            if name in LARGE_WRITES
                                            else {}
                                        ),
                                    }
                                    for name in browser_actions
                                ]
                                + [
                                    {
                                        "method": "POST",
                                        "path": template_route_path(name),
                                        "action": name,
                                        **(
                                            {"request_body_bytes": "rpc"}
                                            if name in TEMPLATE_WRITES
                                            else {}
                                        ),
                                    }
                                    for name in template_routes
                                ]
                                + attachment_routes
                                + appearance_routes
                                + chat_routes
                                + [
                                    {
                                        "method": "GET",
                                        "path": storage_settings.ROUTE,
                                        "action": storage_settings.ACTION,
                                    }
                                    for _ in storage_actions
                                ],
                            },
                        )
                    finally:
                        await worker.caller.close(handle)
                    return ProviderResult({"published": True}, "EFFECT_OCCURRED")
                if (
                    context.provider_object_id == BROWSER
                    and context.principal != observer_principal
                ):
                    raise ProviderFault(
                        "ACCESS_DENIED", "浏览器入口仅供 Observer", effect="NO_EFFECT"
                    )
                if action == storage_settings.ACTION:
                    if context.provider_object_id != BROWSER or storage_report is None:
                        raise ProviderFault(
                            "ACCESS_DENIED", "需要实例目录读取权限", effect="NO_EFFECT"
                        )
                    if arguments:
                        raise ProviderFault(
                            "INVALID_ARGUMENT", "实例目录读取不接受参数", effect="NO_EFFECT"
                        )
                    return ProviderResult(storage_report, "NO_EFFECT")
                if action == ABILITY_CHOICES and ability_catalog:
                    return await read_choices(worker.caller, ability_catalog, context, arguments)
                if action == TEMPLATE_MEMBER_OPTIONS:
                    if not ability_catalog:
                        raise ProviderFault(
                            "PROVIDER_UNAVAILABLE", "能力和模板目录暂不可用", effect="NO_EFFECT"
                        )
                    return await read_member_options(
                        worker.caller, ability_catalog, context, arguments
                    )
                try:
                    if action == BRANCH_CONFIGURE and isinstance(arguments, dict):
                        arguments = {**arguments, "tool_policy_editable": can_bind_tools(context)}
                    if action == RESOLVE_AGENT:
                        result = protocol.agent_access.resolve(
                            context.provider_object_id, arguments
                        )
                    elif context.provider_object_id == TEMPLATE_RESOURCE or (
                        context.provider_object_id == BROWSER and action in template_routes
                    ):
                        if action == "template_endpoints" and agentconf_catalog:
                            result = await model_endpoint_names(
                                worker.caller, agentconf_catalog, arguments, agentconf_formats
                            )
                        else:
                            result = templates.invoke(context.principal, action, arguments)
                    else:
                        result = await protocol.invoke(
                            context.provider_object_id,
                            context,
                            action,
                            arguments,
                        )
                except WorkspacePathError as exc:
                    code = (
                        exc.reason
                        if context.provider_object_id == BROWSER and action == "workspace_attach"
                        else exc.code
                    )
                    raise ProviderFault(code, str(exc), effect="NO_EFFECT") from exc
                except SubjectError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except (StorageError, sqlite3.Error) as exc:
                    raise ProviderFault("STORAGE_UNAVAILABLE", "项目数据操作失败") from exc
                if action == BRANCH_CONFIGURATION:
                    result = {**result, "tool_selection_editable": can_bind_tools(context)}
                if isinstance(result, ProviderResult):
                    return result
                if isinstance(result, Write):
                    return ProviderResult(
                        result.value, "EFFECT_OCCURRED" if result.changed else "NO_EFFECT"
                    )
                if action == "project_get" and agent_routes:
                    result = {
                        **result,
                        "agent_management": True,
                        "agent_delete": DELETE in observer_actions,
                        "agent_workspace": workspace_access,
                        "agent_usage": usage_enabled,
                        **manager_flags,
                        "room_chat": room_chat_enabled,
                        "room_default_branch_write": room_chat_enabled and set_default,
                        "room_history_archive": archive_history,
                    }
                return ProviderResult(result, "NO_EFFECT")

            def download(context: ProviderContext, action: str, arguments: dict) -> DownloadSource:
                if action != room_attachments.READ:
                    raise ProviderFault("NOT_SUPPORTED", "此资源没有独立下载")
                try:
                    return protocol.download_attachment(context.provider_object_id, arguments)
                except SubjectError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except sqlite3.Error as exc:
                    raise ProviderFault("STORAGE_UNAVAILABLE", "项目附件读取失败") from exc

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
                rpc_payload_actions={
                    "project": {
                        **TEMPLATE_PAYLOADS,
                        **{name: ["request", "result"] for name in LARGE_WRITES},
                        "project_agent_get": ["result"],
                        BRANCH_CONFIGURATION: ["result"],
                        ABILITY_LIST: ["result"],
                        room_chat.SEND: ["request"],
                        room_chat.RESPOND: ["request"],
                    },
                    "agent-templates": TEMPLATE_PAYLOADS,
                    HOST_SCHEME["name"]: {
                        name: ["request", "result"] for name in HOST_SCHEME["actions"]
                    },
                },
                download_handler=download,
                channel_caller=worker.caller,
            )
            async with asyncio.TaskGroup() as tasks:
                recovery = tasks.create_task(protocol.recover())
                manager = tasks.create_task(manage_hosts(tools)) if manage_hosts else None
                try:
                    await provider.serve()
                finally:
                    recovery.cancel()
                    if manager is not None:
                        manager.cancel()


if __name__ == "__main__":
    asyncio.run(run())
