"""Project Scheme 的资源定位、动作与项目归属校验。"""

import asyncio
import re
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import is_dataclass
from inspect import Signature, isawaitable, signature
from pathlib import Path

from ghrah.project_runtime.contracts import PROJECT_MOUNT
from ghrah.project_runtime.manager_contract import (
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_CONFIGURE,
    BRANCH_DIRECTORY,
    BRANCH_TRANSCRIPT,
    BRANCH_UPDATE,
    CHAIN_FORK,
    TURN_ADMISSION,
)
from ghrah_kernel.channel_endpoint import DataEndpoint
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import DownloadSource, ProviderResult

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
from .project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from .project_agents import COLLECTION, MEMBER, USAGE, AgentControl, ProjectAgents
from .projects import Projects
from .room_chat import ACTIONS as CHAT_ACTIONS
from .room_chat import ARCHIVE, READ, RESPOND, SEND, SET_DEFAULT, RoomChat
from .room_members import ACTIONS as ROOM_MEMBER_ACTIONS
from .room_members import RoomMembers
from .rooms import Rooms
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
        agent_management: tuple[KernelClient, str, dict] | None = None,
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
        candidates = {
            **self.attachments.handlers(),
            **self.appearance.handlers(),
            **self._projects.handlers(),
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
                lookup_endpoint=lookup_endpoint,
            )
            candidates.update(agents.handlers())
            self.agent_deletions = agents.deletions(db, self.workspaces)
            candidates[DELETE] = self.agent_deletions.delete
            members = RoomMembers(db, self._rooms, self._agents, agents.read_branch)
            candidates.update(members.handlers())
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
        self._handlers: dict[str, tuple[Callable, Signature]] = {}
        self._dto_handlers: dict[str, tuple[str, type]] = {}
        for action, handler in candidates.items():
            handler_signature = signature(handler)
            self._handlers[action] = (handler, handler_signature)
            parameters = tuple(handler_signature.parameters.values())
            if (
                len(parameters) == 1
                and isinstance(parameters[0].annotation, type)
                and is_dataclass(parameters[0].annotation)
            ):
                self._dto_handlers[action] = (parameters[0].name, parameters[0].annotation)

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
            self._projects.queries.status(scope["project_id"])
        return allowed

    def download_attachment(self, path: str, arguments: dict) -> DownloadSource:
        """用已打开的 Room 资源授权读取指定附件。"""
        scope, actions = _resource(path)
        if room_attachments.READ not in actions or scope.keys() != {"project_id", "room_id"}:
            raise SubjectError("ACCESS_DENIED", "附件下载需要 Room 资源")
        if arguments.keys() != {"attachment_id"}:
            raise SubjectError("INVALID_ARGUMENT", "附件下载只接受附件标识")
        metadata, chunks = self.attachments.content(
            **scope, attachment_id=arguments["attachment_id"]
        )

        async def send(endpoint: DataEndpoint) -> None:
            for chunk in chunks:
                await endpoint.write(chunk)

        return DownloadSource(metadata, send)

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
        if action in self._dto_handlers:
            # 单参数数据实体由协议层把已认证主体和具名请求参数一起装配。
            _, entity_type = self._dto_handlers[action]
            try:
                entity = (
                    entity_type(principal=context.principal, **parameters)
                    if action in REQUEST_ACTIONS
                    else entity_type(**parameters)
                )
                handler_signature.bind(entity)
            except TypeError as exc:
                raise SubjectError("INVALID_ARGUMENT", "管理动作的参数不完整或多余") from exc
            positional: tuple = (entity,)
            keyword_parameters: dict = {}
        else:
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
            keyword_parameters = parameters
        if path == BROWSER and action == "workspace_agent_get":
            self._agents.get(project_id=parameters["project_id"], agent_id=parameters["agent_id"])
        if action in ADMISSION_WRITES:
            async with self._admission:
                if action == "workspace_agent_configure":
                    if path == BROWSER:
                        self._agents.writable(parameters["project_id"], parameters["agent_id"])
                    else:
                        self._agents.require_not_retired(parameters["agent_id"])
                return await self._dispatch(handler, positional, keyword_parameters)
        return await self._dispatch(handler, positional, keyword_parameters)

    async def recover(self) -> None:
        """与正常写动作串行恢复 Agent 删除。"""
        if self.agent_deletions is None:
            return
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
