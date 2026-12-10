"""受信 Subject 与 Init 调用的 Core Project Agent 端口。"""

import hashlib
import json
import math
import re
from contextlib import suppress
from dataclasses import asdict
from inspect import signature

from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentRun, AgentTemplate, ProjectAgentSource
from ghrah.agents.execution_policy import SlotLimits
from ghrah.communication.records import DeliveryTarget, RoomAddress
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.provider import ProviderResult

from ..agent_deletion import CORE_RETIRE
from ..agent_manager_contract import EXECUTION_CONFIGURE, MANAGER_ACTIONS
from ..agent_messages import CORE_GET, CORE_MANAGED_SEND, CORE_SEND
from .ability_api import AbilityApi
from .agent_manager import AgentManager, session_room
from .agent_messages import AgentMessages
from .project_execution import ProjectExecution
from .room_messages import PAGE_SIZE, history_before, turn_control_wire, turn_page
from .workspace import WorkspaceClient

_AGENT_ACTIONS = (
    "project_agent_create",
    "project_agent_get",
    "project_agent_configure",
    "project_agent_model",
    "project_room_session",
    "project_agent_usage",
    "project_agent_sessions",
    "project_agent_session_history",
)
ACTIONS = (*_AGENT_ACTIONS, *MANAGER_ACTIONS, CORE_SEND, CORE_GET, CORE_MANAGED_SEND, CORE_RETIRE)


def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise CoreError("INVALID_ARGUMENT", "Project Agent 标识无效")
    return value


class ProjectAgents:
    """将 Core 持久身份与 Init 的进程回执和 Workspace 生效绑定衔接。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        workspace: WorkspaceClient | None,
        execution: ProjectExecution | None = None,
        *,
        abilities: AbilityApi | None = None,
    ) -> None:
        self._core = core
        self._library = library
        self._workspace = workspace
        self._execution = execution
        self._slot_limits = execution.limits if execution is not None else SlotLimits()
        self._running: dict[str, tuple[str, AgentRun]] = {}
        messages = AgentMessages(core)
        self._handlers = dict(
            zip(
                _AGENT_ACTIONS,
                (
                    self.create,
                    self.get,
                    self.configure,
                    self.model,
                    self.room_session,
                    self.usage,
                    self.sessions,
                    self.session_history,
                ),
                strict=True,
            )
        )
        self._handlers.update(
            AgentManager(core, abilities or AbilityApi(core, library), execution).handlers()
        )
        self._handlers.update(
            {
                CORE_SEND: messages.send,
                CORE_GET: messages.get,
                CORE_MANAGED_SEND: messages.send_managed,
            }
        )
        self._handlers[EXECUTION_CONFIGURE] = self.configure_execution
        self._handlers[CORE_RETIRE] = self.retire

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """严格分发受信 Agent 请求。"""
        handler = self._handlers[action]
        try:
            signature(handler).bind(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Core Agent 请求参数无效") from exc
        return handler(**arguments)

    def _members(self, requested: list) -> tuple[tuple[str, str, str], ...]:
        refs = set()
        for entry in requested:
            if not isinstance(entry, dict) or entry.keys() != {
                "package",
                "version",
                "member",
                "kind",
            }:
                raise CoreError("INVALID_ARGUMENT", "能力成员引用无效")
            ref = ToolRef(entry["package"], entry["version"], entry["member"])
            found = self._library.template_candidate(ref)
            if found is None or found["kind"] != entry["kind"]:
                raise CoreError("ABILITY_UNAVAILABLE", "模板中的能力成员版本或宿主已失效")
            refs.add((ref.package, ref.version, ref.member))
        if len(refs) != len(requested):
            raise CoreError("INVALID_ARGUMENT", "能力成员引用重复")
        return tuple(sorted(refs))

    def create(
        self,
        *,
        project_id: str,
        request_id: str,
        template_id: str,
        template_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
        max_iterations: int,
        communication_timeout: float,
        abilities: list,
    ) -> ProviderResult:
        """幂等保存指定模板快照及显式能力，重试直接读取既有回执。"""
        if (
            type(template_revision) is not int
            or not 0 < template_revision <= 2**53 - 1
            or type(max_iterations) is not int
            or not -1 <= max_iterations <= 2**53 - 1
            or type(communication_timeout) not in (int, float)
            or not -1 <= communication_timeout <= 2**53 - 1
            or not math.isfinite(communication_timeout)
            or not isinstance(abilities, list)
            or len(abilities) > 300
        ):
            raise CoreError("INVALID_ARGUMENT", "模板修订或能力快照无效")
        template = AgentTemplate(_id(template_id), model_endpoint, system_prompt)
        fingerprint = hashlib.sha256(
            json.dumps(
                [
                    project_id,
                    template_revision,
                    asdict(template),
                    max_iterations,
                    communication_timeout,
                    abilities,
                ],
                ensure_ascii=False,
                sort_keys=True,
            ).encode()
        ).hexdigest()
        source = ProjectAgentSource(
            _id(project_id),
            _id(request_id),
            fingerprint,
            template_revision,
            max_iterations,
            communication_timeout,
        )
        agent_id, changed = self._core.agents.create_project_agent(
            source, template, lambda: self._members(abilities)
        )
        return ProviderResult(
            {"agent_id": agent_id, "request_id": request_id},
            "EFFECT_OCCURRED" if changed else "NO_EFFECT",
        )

    def get(self, *, project_id: str, agent_id: str) -> ProviderResult:
        """按 Project 归属返回 Core 的配置及运行实例。"""
        source = self._core.agents.project_agent(_id(project_id), _id(agent_id))
        agent = self._core.agents.get(agent_id)
        run = AgentRun(agent_id, agent.instance_id) if agent.instance_id else None
        active = self._core.messages.active_turns(run) if run else ()
        if run is None:
            occupied, wait_reason = 0, "agent_offline"
        elif self._execution is None:
            occupied, wait_reason = len(active), None
        else:
            occupied, wait_reason = self._execution.scheduling_status(run)
        policy = self._core.agents.execution_policy(agent_id, self._slot_limits)
        turn_id, session_id = (
            (active[0].turn_id, active[0].delivery.session_id) if len(active) == 1 else (None, None)
        )
        return ProviderResult(
            {
                **asdict(agent),
                **source,
                "turn_id": turn_id,
                "executing_session_id": session_id,
                "occupied_slots": occupied,
                "turn_slots": policy.effective_slots,
                "execution_policy": policy.wire(),
                "wait_reason": wait_reason,
                "active_turns": [turn_control_wire(turn) for turn in active],
                "suspended_turns": [
                    turn_control_wire(turn)
                    for turn in self._core.messages.suspended_turns(agent_id)
                ],
            },
            "NO_EFFECT",
        )

    def configure_execution(
        self,
        *,
        project_id: str,
        agent_id: str,
        configured_slots: int | None,
        expected_revision: int,
    ) -> ProviderResult:
        """以发行版的实际硬上限限制经过 Project 核对的配置写入。"""
        self._core.agents.project_agent(_id(project_id), _id(agent_id))
        policy, changed = self._core.agents.configure_execution(
            agent_id,
            configured_slots=configured_slots,
            expected_revision=expected_revision,
            limits=self._slot_limits,
        )
        if changed and self._execution is not None:
            self._execution.policy_changed(agent_id)
        return ProviderResult(
            {**policy.wire(), "changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT"
        )

    def model(self, *, project_id: str, agent_id: str) -> ProviderResult:
        """向受管 Worker 提供本次进程接纳所需的配置修订。"""
        self._core.agents.project_agent(_id(project_id), _id(agent_id))
        record = self._core.agents.get(agent_id)
        return ProviderResult(
            {"config_revision": record.config_revision, "model_endpoint": record.model_endpoint},
            "NO_EFFECT",
        )

    def sessions(
        self, *, project_id: str, agent_id: str, cursor: str | None = None
    ) -> ProviderResult:
        """为已核定 Project 的 Agent 分页读取会话目录。"""
        self._core.agents.project_agent(_id(project_id), _id(agent_id))
        rows = self._core.agents.session_page(
            agent_id, after=_id(cursor) if cursor is not None else "", limit=PAGE_SIZE + 1
        )
        items = []
        for session in rows[:PAGE_SIZE]:
            scope = session.room_scope
            if scope is None or scope[0] == project_id:
                items.append(
                    {
                        "session_id": session.session_id,
                        "name": session.name,
                        "room_id": scope[1] if scope else None,
                    }
                )
        return ProviderResult(
            {
                "items": items,
                "next_cursor": rows[PAGE_SIZE - 1].session_id if len(rows) > PAGE_SIZE else None,
            },
            "NO_EFFECT",
        )

    def session_history(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str,
        room_id: str | None = None,
        before: str | None = None,
    ) -> ProviderResult:
        """按已核定的 Agent、会话与来源读取持久轮次。"""
        scope = session_room(
            self._core,
            _id(project_id),
            _id(agent_id),
            _id(session_id),
            _id(room_id) if room_id is not None else None,
        )
        return turn_page(
            self._core.messages.session_turns(
                DeliveryTarget(agent_id, session_id),
                RoomAddress(*scope) if scope else None,
                before=history_before(before),
                limit=PAGE_SIZE + 1,
            )
        )

    def usage(
        self, *, project_id: str, agent_id: str, window: str = "7d", room_id: str | None = None
    ) -> ProviderResult:
        """汇总指定项目 Agent 的模型用量。"""
        self._core.agents.project_agent(_id(project_id), _id(agent_id))
        room = _id(room_id) if room_id is not None else None
        return ProviderResult(self._core.usage.summary(agent_id, window, room), "NO_EFFECT")

    def room_session(
        self, *, project_id: str, room_id: str, agent_id: str, session_id: str | None = None
    ) -> ProviderResult:
        """建立 Room 投递地址，或核对存量会话并取回同一主分支。"""
        if session_id is None:
            session, created = self._core.agents.ensure_room_session(
                _id(project_id), _id(agent_id), _id(room_id)
            )
            session_id = session.session_id
        else:
            session_room(self._core, project_id, agent_id, session_id, room_id)
            created = False
        target = self._core.messages.default_target(agent_id, session_id)
        return ProviderResult(
            {
                "project_id": project_id,
                "room_id": room_id,
                "agent_id": agent_id,
                "session_id": session_id,
                "branch_id": target.branch_id,
            },
            "EFFECT_OCCURRED" if created else "NO_EFFECT",
        )

    def retire(self, *, project_id: str, agent_id: str, finish: bool) -> ProviderResult:
        """由受信 Subject 请求创建删除屏障或在离线时收尾。"""
        if type(finish) is not bool:
            raise CoreError("INVALID_ARGUMENT", "删除阶段无效")
        changed = self._core.agents.retire(_id(project_id), _id(agent_id), finish=finish)
        return ProviderResult({"changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT")

    def configure(
        self,
        *,
        project_id: str,
        agent_id: str,
        expected_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
    ) -> ProviderResult:
        """在 Core 自己的配置修订上写入下次启动使用的配置。"""
        self._core.agents.project_agent(_id(project_id), _id(agent_id))
        record = self._core.agents.update_config(
            agent_id,
            expected_revision=expected_revision,
            model_endpoint=model_endpoint,
            system_prompt=system_prompt,
        )
        return ProviderResult(asdict(record), "EFFECT_OCCURRED")

    async def admit(self, arguments: dict) -> ProviderResult:
        """在进程就绪后建立 Workspace 运行绑定并记入 Core。"""
        if "project_id" not in arguments:
            return ProviderResult({}, "NO_EFFECT")
        if self._workspace is None:
            raise CoreError("WORKSPACE_UNAVAILABLE", "Project Agent 未装配 Workspace")
        project, agent, instance = (
            _id(arguments.get(key)) for key in ("project_id", "agent_id", "instance_id")
        )
        domain = arguments["domain_id"]
        model_path = arguments.get("model_path")
        if model_path is not None and model_path != f"/scheme/agent-model/{instance}":
            raise CoreError("INVALID_ARGUMENT", "模型入口与 Agent 运行实例不一致")
        self._core.agents.project_agent(project, agent)
        if self._core.agents.get(agent).config_revision != arguments.get("config_revision"):
            raise CoreError("AGENT_CONFIG_CONFLICT", "Agent 启动期间模型配置已改变，请重试")
        run = self._core.agents.attach_run(agent, instance)
        try:
            await self._workspace.start(project, run)
        except BaseException:
            self._core.agents.detach_run(run)
            with suppress(CoreError):
                await self._workspace.stop(run, project=project)
            raise
        self._running[domain] = (project, run)
        if model_path is not None and self._execution is not None:
            self._execution.start(run, domain, model_path, project)
        return ProviderResult({"instance_id": run.instance_id}, "EFFECT_OCCURRED")

    async def withdraw(self, arguments: dict) -> ProviderResult:
        """撤销此进程的授权与 Workspace，并中断尚未完成的投递。"""
        target = self._running.pop(arguments["domain_id"], None)
        if target is None:
            return ProviderResult({}, "NO_EFFECT")
        project, run = target
        self._core.agents.detach_run(run)
        if self._execution is not None:
            await self._execution.stop(run)
        try:
            await self._workspace.stop(run, project=project)
        except CoreError as exc:
            if exc.code != "STALE_AGENT_RUN":
                self._running[arguments["domain_id"]] = target
                raise
        return ProviderResult({}, "EFFECT_OCCURRED")
