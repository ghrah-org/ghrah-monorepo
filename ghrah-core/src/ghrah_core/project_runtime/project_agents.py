"""受信 Subject 与 Init 调用的 Core Project Agent 端口。"""

import math
import re
from dataclasses import asdict
from inspect import signature

from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.directory import AgentRun, AgentSession, AgentTemplate, ProjectAgentSource
from ghrah.agents.execution_policy import SlotLimits
from ghrah.communication.records import DeliveryTarget, RoomAddress
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.provider import ProviderResult

from ghrah_core.ability_management.ability_api import AbilityApi

from .agent_manager import AgentManager, branch_storage_scope, session_room
from .agent_messages import AgentMessages
from .branch_graph import init_id
from .contracts import CORE_GET, CORE_MANAGED_SEND, CORE_RETIRE, CORE_SEND
from .creation_policy import CreationPolicy, request_fingerprint
from .manager_contract import (
    BRANCH_DIRECTORY,
    BRANCH_LIFECYCLE_ACTIONS,
    EXECUTION_CONFIGURE,
    MANAGER_ACTIONS,
)
from .project_execution import ProjectExecution
from .room_messages import PAGE_SIZE, history_before, turn_control_wire, turn_page

_AGENT_ACTIONS = (
    "project_agent_create",
    "project_agent_get",
    "project_agent_configure",
    "project_agent_model",
    "project_room_session",
    "project_agent_usage",
    "project_agent_sessions",
    "project_agent_session_history",
    "project_agent_branch_transcript",
)
ACTIONS = (
    *_AGENT_ACTIONS,
    *MANAGER_ACTIONS,
    *BRANCH_LIFECYCLE_ACTIONS,
    CORE_SEND,
    CORE_GET,
    CORE_MANAGED_SEND,
    CORE_RETIRE,
)


def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise CoreError("INVALID_ARGUMENT", "Project Agent 标识无效")
    return value


class ProjectAgents:
    """将 Core 持久身份与 Init 核定的 Agent 运行实例衔接。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        execution: ProjectExecution | None = None,
        *,
        abilities: AbilityApi | None = None,
    ) -> None:
        self._core = core
        self._library = library
        self._execution = execution
        self._slot_limits = execution.limits if execution is not None else SlotLimits()
        self._running: dict[str, AgentRun] = {}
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
                    self.branch_transcript,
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
        self._handlers[BRANCH_DIRECTORY] = self.branch_directory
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
        policy = CreationPolicy.parse(abilities)
        identity = [project_id, template_revision, asdict(template), max_iterations]
        normalized = [*identity, float(communication_timeout)]
        legacy = (
            request_fingerprint([*identity, communication_timeout, abilities])
            if all("default_binding" not in item for item in abilities)
            else None
        )
        source = ProjectAgentSource(
            _id(project_id),
            _id(request_id),
            policy.fingerprint(normalized),
            template_revision,
            max_iterations,
            communication_timeout,
        )

        def bind_defaults(agent_id: str) -> None:
            for name, ref in policy.bindings():
                self._core.abilities.bind_in_transaction(agent_id, name, ref, managed=True)

        agent_id, changed = self._core.agents.create_project_agent(
            source,
            template,
            lambda: policy.require_members(self._library),
            bind_defaults=bind_defaults,
            legacy_fingerprint=legacy,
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
        branch_id: str | None = None,
    ) -> ProviderResult:
        """按已核定的 Agent、会话和分支读取持久轮次。"""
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
                branch_id=branch_id,
            )
        )

    def branch_directory(
        self,
        *,
        project_id: str,
        agent_id: str,
        room_id: str | None = None,
        cursor: str | None = None,
    ) -> ProviderResult:
        """按 Agent 或指定 Room 分页读取不含 Session 的分支目录。"""
        self._core.agents.project_agent(project_id, agent_id)
        storage_scope = None
        if room_id is not None:
            storage_scope = self._core.agents.room_session(project_id, agent_id, room_id).session_id
        rows = self._core.action_chains.directory(
            agent_id, after=cursor, limit=PAGE_SIZE + 1, session_id=storage_scope
        )
        items = []
        for branch, session_name in rows[:PAGE_SIZE]:
            room = AgentSession(agent_id, branch.session_id, session_name).room_scope
            item = asdict(branch)
            del item["session_id"]
            items.append({**item, "room_id": room[1] if room else None})
        next_cursor = items[-1]["branch_id"] if len(rows) > PAGE_SIZE else None
        return ProviderResult(
            {"items": items, "next_cursor": next_cursor, "init_node_id": init_id(agent_id)},
            "NO_EFFECT",
        )

    def branch_transcript(
        self,
        *,
        project_id: str,
        agent_id: str,
        branch_id: str,
        room_id: str | None = None,
        before: str | None = None,
    ) -> ProviderResult:
        """分页读取一条分支可见的对话。"""
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, None
        )
        room = RoomAddress(project_id, room_id) if room_id is not None else None
        return turn_page(
            self._core.messages.session_turns(
                DeliveryTarget(agent_id, session_id),
                room,
                before=history_before(before),
                limit=PAGE_SIZE + 1,
                branch_id=branch_id,
            ),
            legacy=False,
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
            room = RoomAddress(_id(project_id), _id(room_id))
            branch, changed = self._core.contexts.ensure_default_branch(_id(agent_id), room=room)
            session_id, branch_id = branch.session_id, branch.branch_id
        else:
            session_room(self._core, project_id, agent_id, session_id, room_id)
            target = self._core.messages.default_target(agent_id, session_id)
            branch_id, changed = target.branch_id, False
        return ProviderResult(
            {
                "project_id": project_id,
                "room_id": room_id,
                "agent_id": agent_id,
                "session_id": session_id,
                "branch_id": branch_id,
            },
            "EFFECT_OCCURRED" if changed else "NO_EFFECT",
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
        model_options: dict | None = None,
    ) -> ProviderResult:
        """在 Core 自己的配置修订上写入下次启动使用的配置。"""
        self._core.agents.project_agent(_id(project_id), _id(agent_id))
        record = self._core.agents.update_config(
            agent_id,
            expected_revision=expected_revision,
            model_endpoint=model_endpoint,
            system_prompt=system_prompt,
            model_options=model_options,
        )
        return ProviderResult(asdict(record), "EFFECT_OCCURRED")

    async def admit(self, arguments: dict) -> ProviderResult:
        """在进程就绪后接纳运行实例并启用模型轮次。"""
        if "project_id" not in arguments:
            return ProviderResult({}, "NO_EFFECT")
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
        self._running[domain] = run
        if model_path is not None and self._execution is not None:
            self._execution.start(run, domain, model_path, project)
        return ProviderResult({"instance_id": run.instance_id}, "EFFECT_OCCURRED")

    async def withdraw(self, arguments: dict) -> ProviderResult:
        """撤回运行实例并收束尚未完成的投递。"""
        run = self._running.pop(arguments["domain_id"], None)
        if run is None:
            return ProviderResult({}, "NO_EFFECT")
        self._core.agents.detach_run(run)
        if self._execution is not None:
            await self._execution.stop(run)
        return ProviderResult({}, "EFFECT_OCCURRED")
