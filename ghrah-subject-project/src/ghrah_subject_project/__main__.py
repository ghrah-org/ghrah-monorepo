"""启动 Subject Project Provider 并登记 Project 管理根构件。"""

import asyncio
import sqlite3
from pathlib import Path

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .ability_choices import ACTION as ABILITY_CHOICES
from .ability_choices import RESOURCE as ABILITY_RESOURCE
from .ability_choices import read_choices
from .agent_access import ACTION as RESOLVE_AGENT
from .agent_access import CONTRACT as AGENT_ACCESS_CONTRACT
from .agent_access import SCHEME as AGENT_ACCESS_SCHEME
from .agent_access import project_scope
from .project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from .protocol import ACTIONS, BROWSER, MOUNT, WORKSPACE_CONFIG, WORKSPACE_RUNTIME, ProjectProtocol
from .room_chat import ACTIONS as ROOM_CHAT_ACTIONS
from .room_members import ACTIONS as ROOM_MEMBER_ACTIONS
from .storage import SubjectError, Write, open_database
from .task_access import AUTHORIZE as AUTHORIZE_TASK_OPERATOR
from .task_access import CONTRACT as TASK_ACCESS_CONTRACT
from .task_access import SCHEME as TASK_ACCESS_SCHEME
from .task_access import task_operators
from .template_protocol import ACTIONS as TEMPLATE_ACTIONS
from .template_protocol import CONTRACT as TEMPLATE_CONTRACT
from .template_protocol import HTTP_ROOT as TEMPLATE_HTTP_ROOT
from .template_protocol import RESOURCE as TEMPLATE_RESOURCE
from .template_protocol import TemplateProtocol, model_endpoint_names
from .template_store import Templates
from .workspace_effects import DEFAULT_TIMEOUT
from .workspace_git import CHECK_GIT, CONFIRM_GIT

AGENT_ACCESS_ACTIONS = (RESOLVE_AGENT, CHECK_GIT, CONFIRM_GIT)

SCHEMES = [
    {
        "name": "project",
        "contract": "ghrah.projects/v1",
        "actions": [
            *ACTIONS,
            ABILITY_CHOICES,
            *TEMPLATE_ACTIONS,
            *WORKSPACE_CONFIG,
            *WORKSPACE_RUNTIME,
            *PROJECT_AGENT_ACTIONS,
            *ROOM_MEMBER_ACTIONS,
            *ROOM_CHAT_ACTIONS,
        ],
    },
    {"name": "agent-templates", "contract": TEMPLATE_CONTRACT, "actions": list(TEMPLATE_ACTIONS)},
    {
        "name": AGENT_ACCESS_SCHEME,
        "contract": AGENT_ACCESS_CONTRACT,
        "actions": list(AGENT_ACCESS_ACTIONS),
    },
    {
        "name": TASK_ACCESS_SCHEME,
        "contract": TASK_ACCESS_CONTRACT,
        "actions": [AUTHORIZE_TASK_OPERATOR],
    },
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish", "admit", "withdraw"],
    },
]
NODE = "project.management"
HTTP_ROOT = "/api/subject/project"
OBSERVER = Subject("ghrah", "observer", "service").ref


async def run() -> None:
    """在 Kernel 受管生命周期内开放 Project 与浏览器管理入口。"""
    async with connect_worker() as worker:
        config = worker.configuration
        service = config["service_id"]
        ability_catalog = config.get("ability_catalog")
        if ability_catalog is not None and (
            not isinstance(ability_catalog, str) or not ability_catalog.startswith("/")
        ):
            raise ValueError("ability_catalog 必须是绝对 Scheme 路径")
        browser_actions = [*ACTIONS, ABILITY_CHOICES] if ability_catalog else list(ACTIONS)
        agent_routes = config.get("agent_control")
        agent_catalog = config.get("core_agent_catalog", "/scheme/agent/project")
        if agent_routes is not None:
            if (
                not isinstance(agent_routes, dict)
                or not isinstance(agent_catalog, str)
                or not agent_catalog.startswith("/")
            ):
                raise ValueError("Project Agent 控制通道或 Core Scheme 配置无效")
            browser_actions.extend((*PROJECT_AGENT_ACTIONS, *ROOM_MEMBER_ACTIONS))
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
        agentconf_db = config.get("agentconf_db_path")
        if agentconf_db is not None and (not isinstance(agentconf_db, str) or not agentconf_db):
            raise ValueError("agentconf_db_path 必须是非空路径")
        identities = StaticIdentityConfig.from_dict(config["identities"])
        operators = task_operators(
            config.get("task_operators", {}), {subject.ref for subject in identities.subjects}
        )
        protected = config.get("workspace_protected_roots", [])
        if not isinstance(protected, list):
            raise ValueError("workspace_protected_roots 必须是目录列表")
        protected = [config["data_dir"], *protected]
        if agentconf_db:
            protected.append(agentconf_db)
        with open_database(Path(config["data_dir"]) / "project.sqlite3") as db:
            protocol = ProjectProtocol(
                db,
                config.get("workspace_roots", []),
                protected,
                config.get("workspace_shell_timeout_seconds", DEFAULT_TIMEOUT),
                agent_management=(worker.caller, agent_catalog, agent_routes)
                if agent_routes
                else None,
                task_operators=operators,
            )
            templates = TemplateProtocol(
                Templates(db),
                Path(agentconf_db).expanduser() if agentconf_db else None,
                agentconf_formats,
            )

            def open_resource(context: ProviderContext, path: str) -> dict:
                scheme = provider.bound[context.scheme_id]["name"]
                if scheme == "agent-templates" and path == "/":
                    resource = TEMPLATE_RESOURCE
                elif scheme in ("project", AGENT_ACCESS_SCHEME, TASK_ACCESS_SCHEME):
                    resource = path
                else:
                    raise ProviderFault("NOT_FOUND", "Subject 管理资源不存在", effect="NO_EFFECT")
                if resource == BROWSER and context.principal != OBSERVER:
                    raise ProviderFault(
                        "ACCESS_DENIED", "浏览器入口仅供 Observer", effect="NO_EFFECT"
                    )
                try:
                    grant = identities.grant(context.principal, "system", service)
                except ValueError as exc:
                    raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
                try:
                    if scheme in (AGENT_ACCESS_SCHEME, TASK_ACCESS_SCHEME):
                        candidates = (
                            AGENT_ACCESS_ACTIONS
                            if scheme == AGENT_ACCESS_SCHEME
                            else (AUTHORIZE_TASK_OPERATOR,)
                        )
                        actions = [
                            action for action in candidates if action in grant["allowed_actions"]
                        ]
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
                            if action in (*browser_actions, *template_routes)
                        ]
                    else:
                        actions = protocol.open(path, grant["allowed_actions"])
                    if not actions:
                        raise SubjectError("ACCESS_DENIED", "调用者没有此资源的动作许可")
                except SubjectError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                return {
                    "result": "opened",
                    "provider_object_id": resource,
                    "actions": actions,
                    "grant": {**grant, "allowed_actions": actions},
                }

            async def invoke(
                context: ProviderContext, action: str, arguments: dict
            ) -> ProviderResult:
                if action in ("admit", "withdraw"):
                    if context.principal != config["administrator"]:
                        raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                    try:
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
                if action == "publish":
                    if context.principal != config["administrator"]:
                        raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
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
                                "slots": ["project", "navigation", "room"],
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
                                    }
                                    for name in browser_actions
                                ]
                                + [
                                    {
                                        "method": "POST",
                                        "path": TEMPLATE_HTTP_ROOT
                                        + "/"
                                        + name.removeprefix("template_"),
                                        "action": name,
                                    }
                                    for name in template_routes
                                ],
                            },
                        )
                    finally:
                        await worker.caller.close(handle)
                    return ProviderResult({"published": True}, "EFFECT_OCCURRED")
                if context.provider_object_id == BROWSER and context.principal != OBSERVER:
                    raise ProviderFault(
                        "ACCESS_DENIED", "浏览器入口仅供 Observer", effect="NO_EFFECT"
                    )
                if action == ABILITY_CHOICES and ability_catalog:
                    return await read_choices(worker.caller, ability_catalog, context, arguments)
                try:
                    if action == AUTHORIZE_TASK_OPERATOR:
                        result = protocol.task_access.authorize(
                            context.provider_object_id, arguments
                        )
                    elif action == RESOLVE_AGENT:
                        result = protocol.agent_access.resolve(
                            context.provider_object_id, arguments
                        )
                    elif action in (CHECK_GIT, CONFIRM_GIT):
                        result = await protocol.workspace_git.invoke(
                            context.provider_object_id, action, arguments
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
                except SubjectError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except sqlite3.Error as exc:
                    raise ProviderFault("STORAGE_UNAVAILABLE", "项目数据操作失败") from exc
                if isinstance(result, ProviderResult):
                    return result
                if isinstance(result, Write):
                    return ProviderResult(
                        result.value, "EFFECT_OCCURRED" if result.changed else "NO_EFFECT"
                    )
                if action == "project_get" and agent_routes:
                    result = {**result, "agent_management": True}
                return ProviderResult(result, "NO_EFFECT")

            provider = Provider(
                worker.endpoint,
                worker.enrollment,
                SCHEMES,
                open_handler=open_resource,
                invoke_handler=invoke,
            )
            await provider.serve()


if __name__ == "__main__":
    asyncio.run(run())
