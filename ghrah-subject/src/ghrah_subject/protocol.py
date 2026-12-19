"""Project Scheme 的资源定位、动作与项目归属校验。"""

import asyncio
import re
import sqlite3
from collections.abc import Awaitable, Callable
from inspect import Signature, isawaitable, signature
from pathlib import Path

from ghrah_core.project_runtime.contracts import PROJECT_MOUNT
from ghrah_core.project_runtime.manager_contract import (
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_CONFIGURE,
    BRANCH_DIRECTORY,
    BRANCH_TRANSCRIPT,
    BRANCH_UPDATE,
    CHAIN_FORK,
    TURN_ADMISSION,
)
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

from . import agent_messages, appearance, room_attachments
from .agent_access import ProjectAgentAccess
from .agent_deletion import DELETE, AgentDeletions
from .agent_manager_contract import (
    BRANCH_CREATE,
    EXECUTION_CONFIGURE,
    MANAGER_ACTIONS,
    TURN_ACTIONS,
)
from .agent_store import AgentStore
from .bootstrap.provider_host import invoke_project
from .bootstrap.room_queries import directory_dispatcher
from .entity.common import CallContext
from .entity.room_directory import RoomGetInputDTO
from .legacy_handlers import unique_handlers
from .project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from .project_agents import COLLECTION, MEMBER, USAGE, AgentControl, ProjectAgents
from .projects import Projects
from .room_chat import ACTIONS as CHAT_ACTIONS
from .room_chat import ARCHIVE, READ, RESPOND, SEND, SET_DEFAULT, RoomChat
from .room_members import ACTIONS as ROOM_MEMBER_ACTIONS
from .room_members import RoomMembers
from .rooms import Rooms
from .routing.actions import Action
from .routing.dispatch import Dispatcher
from .service.room_directory.queries import RoomDirectoryQueries
from .storage import SubjectError, Write
from .workspace_effects import DEFAULT_TIMEOUT, WorkspaceEffects
from .workspace_runs import WorkspaceRuns
from .workspaces import Workspaces

MOUNT = PROJECT_MOUNT
BROWSER = "/browser"
PATH_ID = r"[0-9a-f]{32}"
PROJECT = rf"/projects/(?P<project_id>{PATH_ID})"
BINDING = PROJECT + r"/agents/(?P<agent_id>[A-Za-z0-9_-]{1,128})/workspace"
WORKSPACE_CONFIG = ("workspace_agent_get", "workspace_agent_configure")
ROOM_COLLECTION = ("room_list", "room_create")
ROOM_ITEM = ("room_get", "room_update", "room_archive", "room_restore")
SCOPES = (
    (r"/", ("project_list", "project_create", agent_messages.MANAGED_SEND, TURN_ADMISSION)),
    (
        PROJECT,
        (
            "project_get",
            "project_update",
            "project_archive",
            "project_restore",
            agent_messages.SEND,
            agent_messages.GET,
        ),
    ),
    (PROJECT + r"/rooms", ROOM_COLLECTION),
    (
        PROJECT + rf"/rooms/(?P<room_id>{PATH_ID})",
        (
            *ROOM_ITEM,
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
    not in (
        TURN_ADMISSION,
        *ROOM_MEMBER_ACTIONS,
        *CHAT_ACTIONS,
        *agent_messages.ACTIONS,
        room_attachments.READ,
    )
)
SCOPES += (
    (BINDING, WORKSPACE_CONFIG),
    (PROJECT + r"/agents", COLLECTION),
    (
        PROJECT + rf"/agents/(?P<agent_id>{PATH_ID})",
        (
            *MEMBER,
            DELETE,
            USAGE,
            *MANAGER_ACTIONS,
            BRANCH_CREATE,
            BRANCH_DIRECTORY,
            BRANCH_TRANSCRIPT,
        ),
    ),
)
AGENT_REQUIRED = (
    *PROJECT_AGENT_ACTIONS,
    *ROOM_MEMBER_ACTIONS,
    *CHAT_ACTIONS,
    *agent_messages.ACTIONS,
)
REQUEST_ACTIONS = frozenset({"project_create", "room_create", "workspace_attach"})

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
        CHAIN_FORK,
        BRANCH_CREATE,
        BRANCH_CONFIGURE,
        BRANCH_UPDATE,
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


def _directory_handlers(rooms: Rooms) -> tuple[tuple[str, Callable], ...]:
    return (
        ("room_create", rooms.create),
        ("room_update", rooms.update),
        ("room_archive", rooms.archive),
        ("room_restore", rooms.restore),
    )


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
        lookup_endpoint: Callable[[str], Awaitable[dict | None]] | None = None,
        dispatcher: Dispatcher | None = None,
        directory: RoomDirectoryQueries | None = None,
        agent_management: tuple[KernelClient, str, dict] | None = None,
    ) -> None:
        if agent_management and (
            dispatcher is None or not dispatcher.enabled(Action.PROJECT_AGENT_CREATE)
        ):
            raise ValueError("project_agent_create 缺少受管创建服务")
        self._admission = asyncio.Lock()
        self._projects = Projects(db)
        self._rooms = Rooms(db, directory)
        self.attachments = room_attachments.RoomAttachments(db, data_dir, self._rooms.directory)
        self.appearance = appearance.Appearance(db)
        self.workspaces = Workspaces(db, protected, project_data_root=project_data_root)
        runs = WorkspaceRuns(self.workspaces)
        effects = WorkspaceEffects(runs, shell_timeout)
        self.workspace_effects = effects
        self._agents = AgentStore(db)
        self.agent_deletions: AgentDeletions | None = None
        self.agent_access = ProjectAgentAccess(self._agents)
        groups = [
            ("RoomAttachments", self.attachments.handlers().items()),
            ("Appearance", self.appearance.handlers().items()),
            ("Projects", self._projects.handlers().items()),
            ("Rooms", _directory_handlers(self._rooms)),
            (
                "Workspaces",
                (
                    ("workspace_list", self.workspaces.list),
                    ("workspace_get", self.workspaces.get),
                    ("workspace_attach", self.workspaces.attach),
                    ("workspace_update", self.workspaces.update),
                    ("workspace_set_default", self.workspaces.set_default),
                    ("workspace_detach", self.workspaces.detach),
                    ("workspace_agent_get", runs.get),
                    ("workspace_agent_configure", runs.configure),
                ),
            ),
        ]
        self._dispatcher = dispatcher or directory_dispatcher(self._rooms.directory)
        self._agent_enabled = agent_management is not None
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
                lookup_endpoint=lookup_endpoint,
            )
            groups.append(("ProjectAgents", agents.handlers().items()))
            self.agent_deletions = agents.deletions(db, self.workspaces)
            groups.append(("AgentDeletions", [(DELETE, self.agent_deletions.delete)]))
            members = RoomMembers(db, self._rooms, self._agents, agents.read_branch)
            groups.append(("RoomMembers", members.handlers().items()))
            chat = RoomChat(
                caller,
                self._projects.queries,
                self._rooms,
                members,
                self._agents,
                self.attachments,
                attachments_enabled=attachments_enabled,
                human_input_enabled=human_input_enabled,
            )
            messages = agent_messages.AgentMessages(
                caller,
                self.agent_access,
                self._agents,
                self._rooms,
            )
            groups.append(
                (
                    "RoomChat/AgentMessages",
                    (
                        (SEND, chat.send),
                        (READ, chat.read),
                        (ARCHIVE, chat.archive),
                        (RESPOND, chat.respond),
                        (SET_DEFAULT, chat.set_default_branch),
                        (agent_messages.SEND, messages.send),
                        (agent_messages.GET, messages.get),
                        (agent_messages.MANAGED_SEND, messages.send_managed),
                    ),
                )
            )
        candidates = unique_handlers(*groups)
        if duplicates := self._dispatcher.routes.keys() & candidates.keys():
            raise ValueError(f"新旧分派重复动作 {sorted(duplicates)}")
        self._handlers: dict[str, tuple[Callable, Signature]] = {}
        for action, handler in candidates.items():
            self._handlers[action] = (handler, signature(handler))

    def _enabled(self, action: str) -> bool:
        if action in self._dispatcher.routes:
            return self._dispatcher.enabled(action) and (
                self._agent_enabled or action not in AGENT_REQUIRED
            )
        return action in self._handlers

    @property
    def legacy_actions(self) -> frozenset[str]:
        """仅旧处理器，供启动时核对新旧分派的完整性。"""
        return frozenset(self._handlers)

    @property
    def actions(self) -> frozenset[str]:
        """装配后实际可通过项目资源调用的动作，尚未与调用者许可取交集。"""
        _, browser = _resource(BROWSER)
        scoped = {action for _, actions in SCOPES for action in actions}
        return frozenset(a for a in scoped.union(browser) if self._enabled(a))

    def open(self, path: str, granted: list[str]) -> list[str]:
        """打开已存在的业务资源，返回入口许可和资源动作的交集。"""
        scope, actions = _resource(path)
        allowed = [action for action in actions if action in granted and self._enabled(action)]
        if not allowed:
            raise SubjectError("ACCESS_DENIED", "调用者没有此资源的动作许可")
        self._require_resource(scope, path)
        return allowed

    def _require_resource(self, scope: dict[str, str], path: str) -> None:
        if "room_id" in scope:
            self._rooms.directory.get(RoomGetInputDTO(**scope))
        elif "workspace_id" in scope:
            self.workspaces.get(**scope)
        elif "agent_id" in scope and path.endswith(scope["agent_id"]):
            self._agents.get(**scope)
        elif "project_id" in scope:
            self._projects.queries.status(scope["project_id"])

    async def invoke(
        self, path: str, context: ProviderContext, action: str, arguments: dict
    ) -> dict | Write | ProviderResult:
        """按资源句柄限定输入并交给对应领域服务。"""
        scope, actions = _resource(path)
        if action not in actions or not self._enabled(action):
            raise SubjectError("ACCESS_DENIED", "动作不属于此管理资源")
        if not isinstance(arguments, dict) or any(
            key in arguments and arguments[key] != value for key, value in scope.items()
        ):
            raise SubjectError("INVALID_ARGUMENT", "请求与资源句柄的归属不一致")
        if scope and ("room_id" in scope or action in ROOM_COLLECTION):
            self._require_resource(scope, path)
        parameters = {**arguments, **scope}
        if action in ADMISSION_WRITES:
            async with self._admission:
                return await self._dispatch(path, context, action, parameters)
        return await self._dispatch(path, context, action, parameters)

    async def _dispatch(
        self, path: str, context: ProviderContext, action: str, parameters: dict
    ) -> dict | Write | ProviderResult:
        if action in self._dispatcher.routes:
            ctx = CallContext(context.principal, path, context.invocation_id, context.deadline)
            return await invoke_project(self._dispatcher, ctx, action, parameters)
        if action == TURN_ADMISSION:
            if context.principal != agent_messages.CORE_PRINCIPAL:
                raise SubjectError("ACCESS_DENIED", "轮次准入仅供 Core 查询")
            if parameters.keys() != {"agent_id", "instance_id", "branch_id", "room_id"}:
                raise SubjectError("INVALID_ARGUMENT", "轮次准入需指定精确的 Agent 实例和分支")
            instance = self.agent_access.for_instance(
                parameters["agent_id"], parameters.pop("instance_id")
            )
            parameters["project_id"] = instance.project_id
        handler, handler_signature = self._handlers[action]
        positional = (
            (context.principal,)
            if action in REQUEST_ACTIONS
            else (context,)
            if action in (*CHAT_ACTIONS, *agent_messages.ACTIONS)
            else ()
        )
        try:
            handler_signature.bind(*positional, **parameters)
        except TypeError as exc:
            raise SubjectError("INVALID_ARGUMENT", "管理动作的参数不完整或多余") from exc
        if path == BROWSER and action == "workspace_agent_get":
            self._agents.get(project_id=parameters["project_id"], agent_id=parameters["agent_id"])
        if action == "workspace_agent_configure":
            if path == BROWSER:
                self._agents.writable(parameters["project_id"], parameters["agent_id"])
            else:
                self._agents.require_not_retired(parameters["agent_id"])
        result = handler(*positional, **parameters)
        if isawaitable(result):
            return await result
        return result

    async def recover(self) -> None:
        """与正常写动作串行恢复 Agent 删除。"""
        if self.agent_deletions is None:
            return
        while True:
            await asyncio.sleep(1)
            async with self._admission:
                await self.agent_deletions.recover_next()
