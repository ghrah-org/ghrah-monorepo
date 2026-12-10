"""Project Scheme 的资源定位、动作与项目归属校验。"""

import asyncio
import re
import sqlite3
from collections.abc import Callable
from inspect import Signature, isawaitable, signature
from pathlib import Path

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

from . import agent_messages, appearance, room_attachments
from .agent_access import ProjectAgentAccess
from .agent_deletion import DELETE, AgentDeletions
from .agent_manager_contract import (
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_CONFIGURE,
    CONTEXT_WRITES,
    EXECUTION_CONFIGURE,
    MANAGER_ACTIONS,
    TURN_ACTIONS,
    TURN_ADMISSION,
)
from .agent_store import AgentStore
from .project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from .project_agents import COLLECTION, MEMBER, SESSION_READS, USAGE, AgentControl, ProjectAgents
from .projects import Projects
from .room_chat import ACTIONS as CHAT_ACTIONS
from .room_chat import ARCHIVE, READ, RESPOND, SEND, SET_DEFAULT, RoomChat
from .room_members import ACTIONS as ROOM_MEMBER_ACTIONS
from .room_members import RoomMembers
from .rooms import Rooms
from .storage import SubjectError, Write
from .task_access import ProjectTaskAccess
from .workspace_effects import DEFAULT_TIMEOUT, WorkspaceEffects
from .workspace_git import WorkspaceGitEvidence
from .workspace_runs import WorkspaceRuns
from .workspaces import Workspaces

MOUNT = "/scheme/project/default"
BROWSER = "/browser"
PATH_ID = r"[0-9a-f]{32}"
PROJECT = rf"/projects/(?P<project_id>{PATH_ID})"
BINDING = PROJECT + r"/agents/(?P<agent_id>[A-Za-z0-9_-]{1,128})/workspace"
WORKSPACE_CONFIG = ("workspace_agent_get", "workspace_agent_configure")
SHELL = "workspace_shell_execute"
WORKSPACE_RUNTIME = (
    "workspace_run_start",
    "workspace_run_stop",
    "workspace_file_scope",
    "workspace_file_write_plan",
    "workspace_file_write_execute",
    "workspace_permission_preview",
    SHELL,
)
SCOPES = (
    (r"/", ("project_list", "project_create")),
    (
        PROJECT,
        (
            "project_get",
            "project_update",
            "project_archive",
            "project_restore",
            *agent_messages.ACTIONS,
        ),
    ),
    (PROJECT + r"/rooms", ("room_list", "room_create")),
    (
        PROJECT + rf"/rooms/(?P<room_id>{PATH_ID})",
        (
            "room_get",
            "room_update",
            "room_archive",
            "room_restore",
            *ROOM_MEMBER_ACTIONS,
            *CHAT_ACTIONS,
            room_attachments.READ,
        ),
    ),
    (PROJECT + r"/workspaces", ("workspace_list", "workspace_attach", "workspace_set_default")),
    (
        PROJECT + rf"/workspaces/(?P<workspace_id>{PATH_ID})",
        ("workspace_get", "workspace_update", "workspace_detach"),
    ),
)
ACTIONS = tuple(
    action
    for _, group in SCOPES
    for action in group
    if action
    not in (*ROOM_MEMBER_ACTIONS, *CHAT_ACTIONS, *agent_messages.ACTIONS, room_attachments.READ)
)
SCOPES += (
    (BINDING, (*WORKSPACE_CONFIG, *(action for action in WORKSPACE_RUNTIME if action != SHELL))),
    (BINDING + "/shell", (SHELL,)),
    (PROJECT + r"/agents", COLLECTION),
    (
        PROJECT + rf"/agents/(?P<agent_id>{PATH_ID})",
        (*MEMBER, DELETE, USAGE, *SESSION_READS, *MANAGER_ACTIONS, TURN_ADMISSION),
    ),
)
REQUEST_ACTIONS = frozenset(
    {"project_create", "room_create", "workspace_attach", "project_agent_create"}
)

ADMISSION_WRITES = frozenset(
    (
        EXECUTION_CONFIGURE,
        BRANCH_COMPACT,
        SEND,
        ARCHIVE,
        RESPOND,
        SET_DEFAULT,
        agent_messages.SEND,
        agent_messages.MANAGED_SEND,
        "room_member_add",
        "room_member_remove",
        "room_archive",
        "room_restore",
        "project_archive",
        "project_restore",
        "project_agent_archive",
        DELETE,
        "workspace_agent_configure",
        *ABILITY_WRITES,
        *CONTEXT_WRITES,
        BRANCH_CONFIGURE,
        *TURN_ACTIONS,
    )
)


def _resource(path: str) -> tuple[dict[str, str], tuple[str, ...]]:
    if path == BROWSER:
        return {}, (
            *ACTIONS,
            *PROJECT_AGENT_ACTIONS,
            *ROOM_MEMBER_ACTIONS,
            *room_attachments.ACTIONS,
            *appearance.ACTIONS,
            *WORKSPACE_CONFIG,
            *CHAT_ACTIONS,
        )
    for pattern, actions in SCOPES:
        match = re.fullmatch(pattern, path)
        if match:
            return match.groupdict(), actions
    raise SubjectError("NOT_FOUND", "Project 管理资源不存在")


class ProjectProtocol:
    """将句柄上的资源标识投影到同一套 Subject 应用服务。"""

    def __init__(
        self,
        db: sqlite3.Connection,
        protected: list[str] | None = None,
        *,
        shell_timeout: float = DEFAULT_TIMEOUT,
        data_dir: Path,
        project_data_root: Path | None = None,
        attachments_enabled: bool = False,
        human_input_enabled: bool = False,
        agent_management: tuple[KernelClient, str, dict] | None = None,
        task_operators: dict[str, dict[str, list[str]]] | None = None,
    ) -> None:
        self._admission = asyncio.Lock()
        self._projects = Projects(db)
        self._rooms = Rooms(db)
        self.attachments = room_attachments.RoomAttachments(db, data_dir)
        self.appearance = appearance.Appearance(db)
        self.workspaces = Workspaces(db, protected, project_data_root=project_data_root)
        runs = WorkspaceRuns(self.workspaces)
        effects = WorkspaceEffects(runs, shell_timeout)
        self.workspace_effects = effects
        self._agents = AgentStore(db)
        self.agent_deletions: AgentDeletions | None = None
        self.agent_access = ProjectAgentAccess(self._agents)
        self.workspace_git = WorkspaceGitEvidence(self.agent_access, runs)
        self.task_access = ProjectTaskAccess(db, self._agents, task_operators or {})
        candidates = {
            **self.attachments.handlers(),
            **self.appearance.handlers(),
            "project_list": self._projects.list,
            "project_create": self._projects.create,
            "project_get": self._projects.get,
            "project_update": self._projects.update,
            "project_archive": self._projects.archive,
            "project_restore": self._projects.restore,
            "room_list": self._rooms.list,
            "room_create": self._rooms.create,
            "room_get": self._rooms.get,
            "room_update": self._rooms.update,
            "room_archive": self._rooms.archive,
            "room_restore": self._rooms.restore,
            "workspace_list": self.workspaces.list,
            "workspace_get": self.workspaces.get,
            "workspace_attach": self.workspaces.attach,
            "workspace_update": self.workspaces.update,
            "workspace_set_default": self.workspaces.set_default,
            "workspace_detach": self.workspaces.detach,
            "workspace_agent_get": runs.get,
            "workspace_agent_configure": runs.configure,
            "workspace_run_start": runs.start,
            "workspace_run_stop": effects.stop,
            "workspace_file_scope": effects.file_scope,
            "workspace_file_write_plan": effects.file_write_plan,
            "workspace_file_write_execute": effects.file_write_execute,
            "workspace_permission_preview": effects.preview,
            SHELL: effects.execute,
        }
        if agent_management:
            caller, target, control = agent_management
            agents = ProjectAgents(
                self._agents,
                runs,
                caller,
                target,
                AgentControl(control),
                self._rooms,
                human_input_enabled=human_input_enabled,
            )
            candidates.update(agents.handlers())
            self.agent_deletions = agents.deletions(db, self.workspaces)
            candidates[DELETE] = self.agent_deletions.delete
            members = RoomMembers(db, self._rooms, self._agents, agents.room_session)
            candidates.update(members.handlers())
            chat = RoomChat(
                caller,
                self._projects,
                self._rooms,
                members,
                self._agents,
                self.attachments,
                attachments_enabled=attachments_enabled,
                human_input_enabled=human_input_enabled,
            )
            messages = agent_messages.AgentMessages(
                caller,
                target,
                self.agent_access,
                self._agents,
                self._rooms,
            )
            candidates.update(
                {
                    SEND: chat.send,
                    READ: chat.read,
                    ARCHIVE: chat.archive,
                    RESPOND: chat.respond,
                    SET_DEFAULT: chat.set_default_branch,
                    agent_messages.SEND: messages.send,
                    agent_messages.GET: messages.get,
                    agent_messages.MANAGED_SEND: messages.send_managed,
                }
            )
        self._handlers: dict[str, tuple[Callable, Signature]] = {
            action: (handler, signature(handler)) for action, handler in candidates.items()
        }

    def open(self, path: str, granted: list[str]) -> list[str]:
        """打开已存在的业务资源，返回入口许可和资源动作的交集。"""
        scope, actions = _resource(path)
        allowed = [action for action in actions if action in granted and action in self._handlers]
        if not allowed:
            raise SubjectError("ACCESS_DENIED", "调用者没有此资源的动作许可")
        if "room_id" in scope:
            self._rooms.get(**scope)
        elif "workspace_id" in scope:
            self.workspaces.get(**scope)
        elif "agent_id" in scope and path.endswith(scope["agent_id"]):
            self._agents.get(**scope)
        elif "project_id" in scope:
            self._projects.get(project_id=scope["project_id"])
        return allowed

    async def invoke(
        self, path: str, context: ProviderContext, action: str, arguments: dict
    ) -> dict | Write | ProviderResult:
        """按资源句柄限定输入并交给对应领域服务。"""
        scope, actions = _resource(path)
        if action not in actions or action not in self._handlers:
            raise SubjectError("ACCESS_DENIED", "动作不属于此管理资源")
        if not isinstance(arguments, dict) or any(
            key in arguments and arguments[key] != value for key, value in scope.items()
        ):
            raise SubjectError("INVALID_ARGUMENT", "请求与资源句柄的归属不一致")
        parameters = {**arguments, **scope}
        positional = (
            (context.principal,)
            if action in REQUEST_ACTIONS
            else (context.caller_domain_id or context.session_id,)
            if action in WORKSPACE_RUNTIME
            else (context,)
            if action in (*CHAT_ACTIONS, *agent_messages.ACTIONS)
            else ()
        )
        handler, handler_signature = self._handlers[action]
        try:
            handler_signature.bind(*positional, **parameters)
        except TypeError as exc:
            raise SubjectError("INVALID_ARGUMENT", "管理动作的参数不完整或多余") from exc
        if path == BROWSER and action == "workspace_agent_get":
            self._agents.get(project_id=parameters["project_id"], agent_id=parameters["agent_id"])
        if action == "workspace_run_start":
            self._agents.require_not_retired(parameters["agent_id"])
        if action in ADMISSION_WRITES:
            async with self._admission:
                if action == "workspace_agent_configure":
                    if path == BROWSER:
                        self._agents.writable(parameters["project_id"], parameters["agent_id"])
                    else:
                        self._agents.require_not_retired(parameters["agent_id"])
                return await self._dispatch(handler, positional, parameters)
        return await self._dispatch(handler, positional, parameters)

    async def recover_agent_deletions(self) -> None:
        """与正常写动作串行恢复尚未完成的 Agent 删除。"""
        if self.agent_deletions is not None:
            while True:
                await asyncio.sleep(1)
                async with self._admission:
                    await self.agent_deletions.recover_next()

    @staticmethod
    async def _dispatch(
        handler: Callable, positional: tuple, parameters: dict
    ) -> dict | Write | ProviderResult:
        result = handler(*positional, **parameters)
        if isawaitable(result):
            return await result
        return result
