"""Core 的 Project Agent 执行链读取和能力管理投影。"""

from dataclasses import asdict
from functools import partial

from ghrah.ability.records import ToolRef
from ghrah.agents.action_chain import ActionNode
from ghrah.agents.directory import AgentRun, AgentSession
from ghrah.chat.actor import MAX_REPLY_BYTES
from ghrah.communication.records import BranchTarget, RoomAddress, TurnControlCommand
from ghrah.communication.turn_control import ControlAction
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import encoded_size, identifier
from ghrah_kernel.provider import ProviderResult

from ghrah_core.ability_management.ability_api import AbilityApi

from .manager_contract import (
    ABILITY_LIST,
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
    BRANCH_CREATE,
    BRANCH_DEFAULT,
    BRANCH_DIRECTORY,
    BRANCH_UPDATE,
    CHAIN_BRANCHES,
    CHAIN_FORK,
    CHAIN_HISTORY,
    CHAIN_NODE,
    CONTEXT_COMPACT,
    CONTEXT_CREATE,
    CONTEXT_STATUS,
    TURN_ABORT,
    TURN_PAUSE,
    TURN_RESUME,
)
from .project_execution import ProjectExecution
from .room_messages import PAGE_SIZE, history_before, turn_control_wire, turn_wire


def session_room(
    core: Core, project_id: str, agent_id: str, session_id: str, room_id: str | None
) -> tuple[str, str] | None:
    """同时核对 Core 的 Project、Agent、Session 和 Room 归属。"""
    identifier(project_id, "项目标识")
    identifier(agent_id, "Agent 标识")
    identifier(session_id, "会话标识")
    if room_id is not None:
        identifier(room_id, "Room 标识")
    core.agents.project_agent(project_id, agent_id)
    session = core.agents.session(agent_id, session_id)
    scope = (project_id, room_id) if room_id is not None else None
    if session.room_scope != scope:
        raise CoreError("SESSION_NOT_FOUND", "Agent 的会话不存在")
    return scope


def branch_storage_scope(
    core: Core,
    project_id: str,
    agent_id: str,
    branch_id: str,
    room_id: str | None,
    session_id: str | None,
) -> str:
    """核定目标分支及 Room 归属，在 Core 内解析旧存储地址。"""
    if session_id is not None:
        session_room(core, project_id, agent_id, session_id, room_id)
        core.messages.branch_target(agent_id, session_id, branch_id)
        return session_id

    resolved = core.messages.branch_session_id(BranchTarget(agent_id, branch_id))
    try:
        session_room(core, project_id, agent_id, resolved, room_id)
    except CoreError as exc:
        if exc.code != "SESSION_NOT_FOUND":
            raise
        raise CoreError("BRANCH_NOT_FOUND", "分支不属于指定 Room 或独立范围") from exc
    return resolved


class AgentManager:
    """复用 Core 链读取与 Ability 权威，核定项目作用域。"""

    def __init__(
        self, core: Core, abilities: AbilityApi, execution: ProjectExecution | None
    ) -> None:
        self._core, self._abilities, self._execution = core, abilities, execution

    def handlers(self) -> dict:
        """登记管理读面与已存在的能力管理操作。"""
        return {
            CHAIN_BRANCHES: self.branches,
            CHAIN_HISTORY: self.history,
            CHAIN_NODE: self.node,
            CHAIN_FORK: self.fork,
            BRANCH_CREATE: self.create_branch,
            BRANCH_DEFAULT: self.default_branch,
            BRANCH_DIRECTORY: self.branch_directory,
            BRANCH_UPDATE: self.update_branch,
            BRANCH_CONFIGURATION: self.configuration,
            BRANCH_CONFIGURE: self.configure,
            CONTEXT_CREATE: self.create_context,
            CONTEXT_COMPACT: self.compact_context,
            CONTEXT_STATUS: self.context_status,
            BRANCH_COMPACT: self.compact_branch,
            BRANCH_COMPACTION_STATUS: self.branch_compaction_status,
            TURN_PAUSE: partial(self.control_turn, "pause"),
            TURN_RESUME: partial(self.control_turn, "resume"),
            TURN_ABORT: partial(self.control_turn, "abort"),
            ABILITY_LIST: self.abilities,
            **{
                name: partial(self.ability_write, action) for name, action in ABILITY_WRITES.items()
            },
        }

    def control_turn(
        self,
        action: str,
        /,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        branch_id: str,
        turn_id: str | None = None,
        delivery_id: str | None = None,
        instance_id: str | None = None,
        generation: int = 0,
        request_id: str | None = None,
        mode: str | None = None,
    ) -> ProviderResult:
        """以原轮次的 Project、Room 和分支归属限定精确控制请求。"""
        legacy = session_id is not None
        branch_storage_scope(self._core, project_id, agent_id, branch_id, room_id, session_id)
        scope = (project_id, room_id) if room_id is not None else None
        target = BranchTarget(agent_id, branch_id)
        if (
            action == "pause"
            and turn_id is None
            and (delivery_id is instance_id is request_id is mode is None and generation == 0)
        ):
            current = self._core.messages.branch_control_turn(target)
            value = turn_control_wire(current) if current else {"state": "idle"}
            return ProviderResult(
                {**_branch_data(value, legacy=legacy), "changed": False}, "NO_EFFECT"
            )
        if not isinstance(turn_id, str) or not isinstance(delivery_id, str) or request_id is None:
            raise CoreError("INVALID_ARGUMENT", "轮次控制需要准确的轮次、投递和请求标识")
        if (action == "pause" and mode not in ("soft", "hard")) or (
            action != "pause" and mode is not None
        ):
            raise CoreError("INVALID_ARGUMENT", "轮次暂停模式无效")
        turn = self._core.messages.turn(agent_id, turn_id)
        room = turn.message.room
        if (
            turn.delivery.branch_id != branch_id
            or ((room.project_id, room.room_id) if room else None) != scope
        ):
            raise CoreError("TURN_NOT_FOUND", "轮次不属于指定的 Project、Room 和分支")
        operation: ControlAction = mode if mode in ("soft", "hard") else action
        command = TurnControlCommand(
            branch_id, turn_id, delivery_id, generation, request_id, instance_id
        )
        if self._execution is None:
            result = self._core.messages.controls.request(agent_id, command, operation)
        else:
            result = self._execution.control(agent_id, command, operation)
        turn, changed = result
        return _write_result((_branch_data(turn_wire(turn), legacy=legacy), changed))

    def branches(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        cursor: str | None = None,
    ) -> ProviderResult:
        """按 Agent 分页列出分支，或读取已核定的会话目录。"""
        if session_id is None:
            if room_id is not None:
                raise CoreError("INVALID_ARGUMENT", "分支目录按 Agent 查询")
            self._core.agents.project_agent(project_id, agent_id)
            rows = self._core.action_chains.directory(agent_id, after=cursor, limit=PAGE_SIZE + 1)
            items = [{**asdict(row), "session_name": label} for row, label in rows[:PAGE_SIZE]]
            next_cursor = items[-1]["branch_id"] if len(rows) > PAGE_SIZE else None
            return ProviderResult({"items": items, "next_cursor": next_cursor}, "NO_EFFECT")
        if cursor is not None:
            raise CoreError("INVALID_ARGUMENT", "会话目录不使用 Agent 游标")
        session_room(self._core, project_id, agent_id, session_id, room_id)
        rows = self._core.action_chains.branches(agent_id, session_id)
        return ProviderResult({"items": [asdict(row) for row in rows]}, "NO_EFFECT")

    def history(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        branch_id: str,
        room_id: str | None = None,
        before: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> ProviderResult:
        """使用十进制游标倒序读取有界节点页。"""
        legacy = session_id is not None
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, session_id
        )
        if type(limit) is not int or not 1 <= limit <= PAGE_SIZE:
            raise CoreError("INVALID_ARGUMENT", "ActionChain 分页条数无效")
        chains = self._core.action_chains
        with chains.snapshot():
            rows = chains.history(
                agent_id, session_id, branch_id, before=history_before(before), limit=limit + 1
            )
            usage = (
                self._core.usage.visible(agent_id, session_id, rows[0].node_id if rows else None)
                if before is None
                else None
            )
        items = [_branch_data(_node_data(row), legacy=legacy) for row in rows[:limit]]
        return ProviderResult(
            {
                "items": items,
                "next_cursor": items[-1]["sequence"] if len(rows) > limit else None,
                "usage": usage,
            },
            "NO_EFFECT",
        )

    def node(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        node_id: str,
        room_id: str | None = None,
        branch_id: str | None = None,
    ) -> ProviderResult:
        """读取目标分支内节点的执行引用和错误回执。"""
        legacy = session_id is not None
        if branch_id is None:
            if session_id is None:
                raise CoreError("INVALID_ARGUMENT", "读取节点需要指定分支")
            session_room(self._core, project_id, agent_id, session_id, room_id)
        else:
            session_id = branch_storage_scope(
                self._core, project_id, agent_id, branch_id, room_id, session_id
            )
        identifier(node_id, "节点标识")
        chains = self._core.action_chains
        with chains.snapshot():
            node = chains.node(agent_id, session_id, node_id)
            detail = _branch_data(_node_data(node), legacy=legacy)
            if node.kind == "model_replied":
                text = self._core.usage.reply_text(node.node_id)
                if text is not None and encoded_size(text) > MAX_REPLY_BYTES:
                    text = text[:2_048] + "\n…（较长回复已截取）"
                detail["model_text"] = text
            if branch_id is None:
                return ProviderResult(detail, "NO_EFFECT")
            head = chains.visible_head(session_id, branch_id, node_id)
            reason = chains.fork_reason(node, branch_id)
            usage = (
                self._core.usage.visible(agent_id, session_id, head, node.turn_id)
                if node.turn_id
                else None
            )
        return ProviderResult({**detail, "fork_reason": reason, "turn_usage": usage}, "NO_EFFECT")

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
            items.append({**_branch_data(asdict(branch)), "room_id": room[1] if room else None})
        next_cursor = items[-1]["branch_id"] if len(rows) > PAGE_SIZE else None
        return ProviderResult({"items": items, "next_cursor": next_cursor}, "NO_EFFECT")

    def create_branch(
        self,
        *,
        project_id: str,
        agent_id: str,
        name: str,
        request_id: str,
        room_id: str | None = None,
    ) -> ProviderResult:
        """由 Core 从空根创建独立或 Room 范围下的分支。"""
        self._core.agents.project_agent(project_id, agent_id)
        room = RoomAddress(project_id, room_id) if room_id is not None else None
        value, changed = self._core.contexts.create_branch(agent_id, name, request_id, room=room)
        return _write_result(({**_branch_data(value), "room_id": room_id}, changed))

    def default_branch(
        self, *, project_id: str, agent_id: str, room_id: str | None = None
    ) -> ProviderResult:
        """取得或创建由 Core 管理的初始默认分支。"""
        self._core.agents.project_agent(project_id, agent_id)
        room = RoomAddress(project_id, room_id) if room_id is not None else None
        branch, changed = self._core.contexts.ensure_default_branch(agent_id, room=room)
        if branch.archived:
            raise CoreError("BRANCH_ARCHIVED", "初始默认分支已归档")
        return _write_result(({**_branch_data(asdict(branch)), "room_id": room_id}, changed))

    def create_context(
        self,
        *,
        project_id: str,
        agent_id: str,
        name: str,
        request_id: str,
        named_branch: bool = False,
    ) -> ProviderResult:
        """在项目 Agent 下创建一个独立上下文。"""
        identifier(project_id, "项目标识")
        identifier(agent_id, "Agent 标识")
        self._core.agents.project_agent(project_id, agent_id)
        if type(named_branch) is not bool:
            raise CoreError("INVALID_ARGUMENT", "分支创建模式无效")
        return _write_result(
            self._core.contexts.create(agent_id, name, request_id, named_branch=named_branch)
        )

    def fork(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        branch_id: str,
        node_id: str,
        name: str,
        request_id: str,
        terminal_only: bool = False,
    ) -> ProviderResult:
        """从选定分支的节点派生另一个分支。"""
        if type(terminal_only) is not bool:
            raise CoreError("INVALID_ARGUMENT", "派生模式无效")
        legacy = session_id is not None
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, session_id
        )
        value, changed = self._core.contexts.fork(
            agent_id,
            session_id,
            branch_id,
            node_id,
            name,
            request_id,
            terminal_only=terminal_only,
            checked=not terminal_only,
        )
        return _write_result((_branch_data(value, legacy=legacy), changed))

    def update_branch(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        branch_id: str,
        name: str | None = None,
        expected_name: str | None = None,
        archive: bool = False,
        default_branch_id: str | None = None,
    ) -> ProviderResult:
        """沿已核定作用域重命名或归档分支。"""
        if type(archive) is not bool:
            raise CoreError("INVALID_ARGUMENT", "分支更新模式无效")
        if default_branch_id is not None:
            identifier(default_branch_id, "Room 默认分支")
        legacy = session_id is not None
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, session_id
        )
        value, changed = self._core.contexts.update_branch(
            agent_id,
            session_id,
            branch_id,
            name=name,
            expected_name=expected_name,
            archive=archive,
            room_bound=room_id is not None,
            default_branch=default_branch_id,
        )
        return _write_result((_branch_data(value, legacy=legacy), changed))

    def configuration(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        branch_id: str,
    ) -> ProviderResult:
        """读取所选分支当前的配置快照。"""
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, session_id
        )
        return ProviderResult(
            self._core.contexts.configuration(agent_id, session_id, branch_id), "NO_EFFECT"
        )

    def configure(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
        tool_selection: list[dict] | None = None,
        tool_policy_editable: bool = True,
    ) -> ProviderResult:
        """在指定分支提交新的执行配置。"""
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, session_id
        )
        return _write_result(
            self._core.contexts.configure(
                agent_id,
                session_id,
                branch_id,
                expected_head,
                configuration,
                request_id,
                tool_selection=tool_selection,
                tool_policy_editable=tool_policy_editable,
            )
        )

    def compact_context(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str,
        room_id: str | None,
        instance_id: str,
        request_id: str,
    ) -> ProviderResult:
        """受理选定会话的压缩并交由确切运行实例执行。"""
        scope = session_room(self._core, project_id, agent_id, session_id, room_id)
        identifier(instance_id, "Agent 实例标识")
        if self._execution is None:
            raise CoreError("MODEL_UNAVAILABLE", "Agent 模型执行服务不可用")
        room = RoomAddress(*scope) if scope else None
        return _write_result(
            self._execution.start_compaction(
                AgentRun(agent_id, instance_id), session_id, room, request_id
            )
        )

    def context_status(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str,
        room_id: str | None,
        request_id: str,
    ) -> ProviderResult:
        """读取该会话下已受理的压缩回执。"""
        session_room(self._core, project_id, agent_id, session_id, room_id)
        return ProviderResult(
            self._core.contexts.status(agent_id, session_id, request_id), "NO_EFFECT"
        )

    def compact_branch(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        branch_id: str,
        expected_head: str,
        request_id: str,
    ) -> ProviderResult:
        """在核对全部会话归属后受理指定链头的分支压缩。"""
        legacy = session_id is not None
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, session_id
        )
        result = self._core.branch_compactions.submit(
            agent_id, session_id, branch_id, expected_head, request_id
        )
        if result[1] and self._execution is not None:
            self._execution.policy_changed(agent_id)
        value, changed = result
        return _write_result((_branch_data(value, legacy=legacy), changed))

    def branch_compaction_status(
        self,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        room_id: str | None = None,
        branch_id: str,
        request_id: str | None = None,
    ) -> ProviderResult:
        """返回压缩请求及当前分支可见的摘要版本。"""
        legacy = session_id is not None
        session_id = branch_storage_scope(
            self._core, project_id, agent_id, branch_id, room_id, session_id
        )
        value = self._core.branch_compactions.status(agent_id, session_id, branch_id, request_id)
        value = _branch_data(value, legacy=legacy)
        if not legacy and value["request"] is not None:
            value["request"] = _branch_data(value["request"])
        return ProviderResult(value, "NO_EFFECT")

    def abilities(
        self, *, project_id: str, agent_id: str, cursor: dict | None = None
    ) -> ProviderResult:
        """用现有能力目录和授权读面展示该 Agent 的能力。"""
        identifier(project_id, "项目标识")
        identifier(agent_id, "Agent 标识")
        self._core.agents.project_agent(project_id, agent_id)
        page = self._abilities.catalog_list(cursor=cursor).value
        items = []
        for member in page["items"]:
            ref = ToolRef(member["package"], member["version"], member["member"])
            access = self._abilities.inspect(agent_id=agent_id, ref=asdict(ref)).value
            items.append({**member, **access})
        return ProviderResult({**page, "items": items}, "NO_EFFECT")

    def ability_write(
        self, action: str, /, *, project_id: str, agent_id: str, **arguments
    ) -> ProviderResult:
        """在确认项目归属后调用原有授权应用服务，保留效果回执。"""
        identifier(project_id, "项目标识")
        identifier(agent_id, "Agent 标识")
        self._core.agents.project_agent(project_id, agent_id)
        result = self._abilities.invoke(action, {**arguments, "agent_id": agent_id})
        return ProviderResult(
            {**result.value, "changed": result.reported_effect == "EFFECT_OCCURRED"},
            result.reported_effect,
        )


def _branch_data(value: dict, *, legacy: bool = False) -> dict:
    return value if legacy else {name: item for name, item in value.items() if name != "session_id"}


def _write_result(result: tuple[dict, bool]) -> ProviderResult:
    value, changed = result
    return ProviderResult(
        {**value, "changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT"
    )


def _node_data(node: ActionNode) -> dict:
    return {**asdict(node), "sequence": str(node.sequence)}
