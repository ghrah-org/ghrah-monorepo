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
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
)
from ghrah.project_runtime.provider_calls import call_provider
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import (
    DownloadSource,
    Provider,
    ProviderFault,
    ProviderResult,
    check_write_result,
)
from ghrah_kernel.worker import connect_worker

from . import agent_messages, storage_settings
from .ability_choices import ACTION as ABILITY_CHOICES
from .ability_choices import RESOURCE as ABILITY_RESOURCE
from .ability_choices import read_choices
from .ability_hosts import PUBLISH as PUBLISH_TOOLS
from .ability_hosts import SCHEME as HOST_SCHEME
from .ability_hosts import SubjectHosts
from .adapters.kernel.room_download import download_source
from .agent_access import ACTION as RESOLVE_AGENT
from .agent_access import SCHEME as AGENT_ACCESS_SCHEME
from .agent_access import project_scope
from .agent_deletion import DELETE
from .agent_manager_contract import manager_browser_grants
from .agent_runtime.endpoint_options import endpoint_profile
from .bootstrap import room_attachments
from .bootstrap.composition import compose_templates, project_agents
from .bootstrap.declarations import (
    LARGE_PAYLOADS,
    SCHEMES,
    TEMPLATE_PAYLOADS,
)
from .bootstrap.lifecycle import expire_uploads, recover_creations
from .bootstrap.provider_host import invoke_template, template_context
from .bootstrap.publication import browser_publication, room_browser
from .bootstrap.room_queries import room_queries
from .bootstrap.rooms import attachment_commands, room_bindings
from .bootstrap.validation import (
    browser_templates,
    legacy_actions,
    load_contract,
    validate_contract,
)
from .config import SubjectConfig
from .project_agents import BASE_BROWSER_ACTIONS, TURN_ADMISSION
from .project_agents import USAGE as AGENT_USAGE
from .protocol import (
    ACTIONS,
    BROWSER,
    MOUNT,
    ROOM_MEMBER_ACTIONS,
    WORKSPACE_CONFIG,
    ProjectProtocol,
)
from .results import StorageError, SubjectError, Write
from .storage import open_database
from .template_protocol import ACTIONS as TEMPLATE_ACTIONS
from .template_protocol import RESOURCE as TEMPLATE_RESOURCE
from .workspace_effects import DEFAULT_TIMEOUT
from .workspace_tools import workspace_hosts
from .workspaces import WorkspacePathError

NODE = "project.management"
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
                or not {"path", "token"} <= agent_routes.keys()
                or not isinstance(agent_catalog, str)
                or not agent_catalog.startswith("/")
            ):
                raise ValueError("Project Agent 控制通道或 Core Scheme 配置无效")
            browser_actions.extend((*BASE_BROWSER_ACTIONS, *ROOM_MEMBER_ACTIONS))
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
        template_routes = browser_templates(config, observer_actions)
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
        rooms = room_browser(config, observer_actions)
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
            agents, reconciler = (
                project_agents(db, worker.caller, agent_catalog, config)
                if agent_routes
                else (None, None)
            )
            queries = room_queries(db)
            uploads = attachment_commands(db, subject_config.database.parent)
            lifetime.callback(uploads.close)
            dispatcher = compose_templates(
                db,
                worker.caller,
                database=subject_config.agentconf_db_path,
                agentconf=agentconf_catalog,
                formats=agentconf_formats,
                abilities=ability_catalog,
                agents=agents,
                domains=room_bindings(
                    db,
                    (worker.caller, agent_catalog) if agent_routes else None,
                    queries,
                    uploads,
                    attachments_enabled=rooms.attachments,
                    human_input_enabled=rooms.human_input,
                ),
                check_write=check_write_result,
            )
            protocol = ProjectProtocol(
                db,
                [
                    *map(str, subject_config.workspace_protected_roots),
                    *instance_storage.get("init_protected", []),
                ],
                dispatcher=dispatcher,
                queries=queries,
                uploads=uploads,
                shell_timeout=config.get("workspace_shell_timeout_seconds", DEFAULT_TIMEOUT),
                data_dir=subject_config.database.parent,
                project_data_root=subject_config.project_data_root,
                human_input_enabled=rooms.human_input,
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
            lifetime.callback(protocol.appearance.close)
            storage_report = (
                storage_settings.report(subject_config, config, os.environ, protocol.workspaces)
                if storage_settings.ACTION in observer_actions
                else None
            )
            contract = load_contract()
            payloads = validate_contract(
                contract,
                SCHEMES,
                dispatcher.routes.keys(),
                legacy_actions(protocol.legacy_actions, bool(agent_routes)),
                TEMPLATE_PAYLOADS,
                LARGE_PAYLOADS,
            )

            traditional_routes, published_actions = browser_publication(
                config,
                contract["rooms"],
                observer_actions,
                protocol.actions,
                browser_actions,
                template_routes,
                rooms,
            )
            if missing := set(template_routes) - dispatcher.enabled_actions:
                raise ValueError(f"模板动作未装配 {sorted(missing)}")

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
                                "routes": traditional_routes,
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
                try:
                    allowed = identities.grant(context.principal, "system", service)[
                        "allowed_actions"
                    ]
                except ValueError as exc:
                    raise ProviderFault(
                        "ACCESS_DENIED", "调用主体未获授权", effect="NO_EFFECT"
                    ) from exc
                scheme = provider.bound[context.scheme_id]["name"]
                if (
                    action not in allowed
                    or (context.provider_object_id == BROWSER and action not in published_actions)
                    or (
                        action not in TEMPLATE_ACTIONS
                        and scheme
                        != (AGENT_ACCESS_SCHEME if action == RESOLVE_AGENT else "project")
                    )
                ):
                    raise ProviderFault(
                        "ACCESS_DENIED", "动作未获授权或入口不匹配", effect="NO_EFFECT"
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
                try:
                    if action == BRANCH_CONFIGURE and isinstance(arguments, dict):
                        arguments = {**arguments, "tool_policy_editable": can_bind_tools(context)}
                    if action == RESOLVE_AGENT:
                        result = protocol.agent_access.resolve(
                            context.provider_object_id, arguments
                        )
                    elif action in TEMPLATE_ACTIONS:
                        ctx = template_context(
                            context,
                            scheme,
                            action,
                            allowed,
                            observer_principal,
                            template_routes,
                        )
                        return await invoke_template(dispatcher, ctx, action, arguments)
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
                        "room_chat": rooms.chat,
                        "room_default_branch_write": rooms.set_default,
                        "room_history_archive": rooms.archive_history,
                    }
                return ProviderResult(result, "NO_EFFECT")

            def download(context: ProviderContext, action: str, arguments: dict) -> DownloadSource:
                if action != room_attachments.READ:
                    raise ProviderFault("NOT_SUPPORTED", "此资源没有独立下载")
                try:
                    scope = protocol.attachment_scope(context.provider_object_id)
                    return download_source(queries.attachments, scope, arguments)
                except SubjectError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except (StorageError, sqlite3.Error) as exc:
                    raise ProviderFault(
                        "STORAGE_UNAVAILABLE", "项目附件读取失败", effect="NO_EFFECT"
                    ) from exc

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
                rpc_payload_actions=payloads,
                download_handler=download,
                channel_caller=worker.caller,
            )
            async with asyncio.TaskGroup() as tasks, recover_creations(tasks, reconciler):
                recovery = tasks.create_task(protocol.recover())
                expiry = tasks.create_task(expire_uploads(uploads))
                manager = tasks.create_task(manage_hosts(tools)) if manage_hosts else None
                try:
                    await provider.serve()
                finally:
                    recovery.cancel()
                    expiry.cancel()
                    if manager is not None:
                        manager.cancel()


if __name__ == "__main__":
    asyncio.run(run())
