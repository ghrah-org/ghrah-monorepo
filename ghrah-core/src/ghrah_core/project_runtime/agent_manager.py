"""Core 的 Project Agent 执行链读取和能力管理投影。"""

from dataclasses import asdict
from functools import partial

from ghrah.ability.records import ToolRef
from ghrah.agents.scheduler import AgentScheduler
from ghrah.chat.actor import MAX_REPLY_BYTES
from ghrah.communication.records import BranchTarget, RoomAddress, TurnControlCommand
from ghrah.communication.turn_control import ControlAction
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import encoded_size, identifier
from ghrah_kernel.provider import ProviderResult

from ghrah_core.ability_management.ability_api import AbilityApi

from .branch_graph import branch_cursor, history_items, init_data, init_id, node_data
from .chain_topology import MAX_BRANCHES, topology
from .manager_contract import (
    ABILITY_LIST,
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
    BRANCH_CREATE,
    BRANCH_DEFAULT,
    BRANCH_UPDATE,
    CHAIN_BRANCHES,
    CHAIN_FORK,
    CHAIN_HISTORY,
    CHAIN_NODE,
    CHAIN_TOPOLOGY,
    CHAIN_TURN,
    TURN_ABORT,
    TURN_PAUSE,
    TURN_RESUME,
)
from .project_sources import ProjectSources
from .room_messages import PAGE_SIZE, history_before, turn_control_wire, turn_wire


class AgentManager:
    """复用 Core 链读取与 Ability 权威，核定项目作用域。"""

    def __init__(self, core: Core, abilities: AbilityApi, execution: AgentScheduler | None) -> None:
        self._sources = ProjectSources(core.agents)
        self._core, self._abilities, self._execution = core, abilities, execution

    def handlers(self) -> dict:
        """登记管理读面与已存在的能力管理操作。"""
        return {
            CHAIN_BRANCHES: self.branches,
            CHAIN_HISTORY: self.history,
            CHAIN_NODE: self.node,
            CHAIN_TOPOLOGY: self.topology,
            CHAIN_TURN: self.turn,
            CHAIN_FORK: self.fork,
            BRANCH_CREATE: self.create_branch,
            BRANCH_DEFAULT: self.default_branch,
            BRANCH_UPDATE: self.update_branch,
            BRANCH_CONFIGURATION: self.configuration,
            BRANCH_CONFIGURE: self.configure,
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
        agent_id: str,
        project_id: str | None = None,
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
        self._core.action_chains.read_branch(agent_id, branch_id)
        scope = _message_room(project_id, room_id)
        target = BranchTarget(agent_id, branch_id)
        if (
            action == "pause"
            and turn_id is None
            and (delivery_id is instance_id is request_id is mode is None and generation == 0)
        ):
            current = self._core.messages.branch_control_turn(target)
            value = (
                turn_control_wire(current)
                if current and (scope is None or current.message.room == scope)
                else {"state": "idle"}
            )
            return ProviderResult({**value, "changed": False}, "NO_EFFECT")
        if not isinstance(turn_id, str) or not isinstance(delivery_id, str) or request_id is None:
            raise CoreError("INVALID_ARGUMENT", "轮次控制需要准确的轮次、投递和请求标识")
        if (action == "pause" and mode not in ("soft", "hard")) or (
            action != "pause" and mode is not None
        ):
            raise CoreError("INVALID_ARGUMENT", "轮次暂停模式无效")
        turn = self._core.messages.turn(agent_id, turn_id)
        room = turn.message.room
        if turn.delivery.branch_id != branch_id or (scope is not None and room != scope):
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
        return _write_result((turn_wire(turn), changed))

    def branches(
        self,
        *,
        agent_id: str,
        cursor: str | None = None,
        order: str = "id",
    ) -> ProviderResult:
        """按 Agent 分页列出分支及链头。"""
        rows = self._core.action_chains.directory(
            agent_id, after=cursor, limit=PAGE_SIZE + 1, order=order
        )
        items = [
            {**_branch_data(asdict(branch)), **activity} for branch, activity in rows[:PAGE_SIZE]
        ]
        next_cursor = branch_cursor(order, items[-1]) if len(rows) > PAGE_SIZE else None
        return ProviderResult({"items": items, "next_cursor": next_cursor}, "NO_EFFECT")

    def history(
        self,
        *,
        agent_id: str,
        branch_id: str,
        before: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> ProviderResult:
        """使用十进制游标倒序读取有界节点页。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        if type(limit) is not int or not 1 <= limit <= PAGE_SIZE:
            raise CoreError("INVALID_ARGUMENT", "ActionChain 分页条数无效")
        before_sequence = history_before(before)
        chains = self._core.action_chains
        with chains.snapshot():
            rows = chains.history(agent_id, branch_id, before=before_sequence, limit=limit + 1)
            usage = (
                self._core.usage.visible(agent_id, rows[0].node_id if rows else None)
                if before is None
                else None
            )
        items, next_cursor = history_items(
            rows, limit=limit, before=before_sequence, agent_id=agent_id
        )
        return ProviderResult(
            {"items": items, "next_cursor": next_cursor, "usage": usage}, "NO_EFFECT"
        )

    def topology(self, *, agent_id: str, branches: list) -> ProviderResult:
        """按 Agent 和分支读取有限的真实祖先路径。"""
        if not isinstance(branches, list) or not 1 <= len(branches) <= MAX_BRANCHES:
            raise CoreError("INVALID_ARGUMENT", "请选择一至六条分支")
        chains = self._core.action_chains
        with chains.snapshot():
            selected = {}
            for address in branches:
                if not isinstance(address, dict) or set(address) != {"branch_id"}:
                    raise CoreError("INVALID_ARGUMENT", "分支轨迹地址无效")
                branch_id = address["branch_id"]
                branch = chains.read_branch(agent_id, branch_id)
                if branch_id in selected:
                    raise CoreError("INVALID_ARGUMENT", "分支轨迹地址重复")
                selected[branch_id] = branch
            return ProviderResult(topology(chains, agent_id, list(selected.values())), "NO_EFFECT")

    def turn(
        self,
        *,
        project_id: str | None = None,
        agent_id: str,
        branch_id: str,
        turn_id: str,
        room_id: str | None = None,
        before_step: str | None = None,
    ) -> ProviderResult:
        """读取所选分支上的轮次、触发消息、工具进度与有界执行步骤。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        identifier(turn_id, "轮次标识")
        if before_step is not None:
            identifier(before_step, "步骤游标")
        chains = self._core.action_chains
        with chains.snapshot():
            head = chains.read_branch(agent_id, branch_id).head_node_id
            if head is None:
                raise CoreError("TURN_NOT_FOUND", "分支尚无链头")
            room = _message_room(project_id, room_id)
            turn, progress = chains.inspection.turn(
                agent_id, branch_id, head, turn_id, room, before_step
            )
            wire = turn_wire(turn)
            if progress["clipped"]:
                wire.update(
                    reply=None,
                    finished_at=None,
                    error=None,
                    instance_id=None,
                    delivery_id=None,
                    generation=0,
                    pause_mode=None,
                )
            value = {
                **wire,
                **progress,
                "branch_id": branch_id,
                "head_node_id": head,
                "sender_is_agent": turn.message.sender_is_agent,
                "sender_id": turn.message.sender_id,
                "usage": self._core.usage.visible(agent_id, head, turn_id),
            }
        return ProviderResult(value, "NO_EFFECT")

    def node(
        self,
        *,
        agent_id: str,
        node_id: str,
        branch_id: str,
        diagnostic_after: int = 0,
    ) -> ProviderResult:
        """读取目标分支内节点的执行引用和错误回执。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        identifier(node_id, "节点标识")
        if node_id == init_id(agent_id):
            return ProviderResult({**init_data(agent_id), "fork_reason": None}, "NO_EFFECT")
        chains = self._core.action_chains
        with chains.snapshot():
            node = chains.node(agent_id, node_id)
            detail = node_data(node, agent_id)
            if node.kind == "model_replied":
                text = self._core.usage.reply_text(node.node_id)
                if text is not None and encoded_size(text) > MAX_REPLY_BYTES:
                    text = text[:2_048] + "\n…（较长回复已截取）"
                detail["model_text"] = text
            head = chains.visible_head(agent_id, branch_id, node_id)
            detail["failure_log"] = chains.inspection.failure(node, diagnostic_after)
            reason = chains.fork_reason(node, branch_id)
            usage = self._core.usage.visible(agent_id, head, node.turn_id) if node.turn_id else None
        return ProviderResult({**detail, "fork_reason": reason, "turn_usage": usage}, "NO_EFFECT")

    def create_branch(self, *, agent_id: str, name: str, request_id: str) -> ProviderResult:
        """由 Core 从 Agent 的共同逻辑根创建分支。"""
        value, changed = self._core.contexts.create_branch(agent_id, name, request_id)
        return _write_result(({**_branch_data(value), "init_node_id": init_id(agent_id)}, changed))

    def default_branch(self, *, agent_id: str, branch_id: str | None = None) -> ProviderResult:
        """读取默认分支或核对指定分支的归属、写入状态与 Head。"""
        chains = self._core.action_chains
        if branch_id is None:
            branch_id = chains.default_branch(agent_id).branch_id
        identifier(branch_id, "分支标识")
        branch = chains.require_writable(agent_id, branch_id)
        if branch.head_node_id is None:
            raise CoreError("BRANCH_NOT_FOUND", "Agent 分支尚无链头")
        return ProviderResult(
            {**_branch_data(asdict(branch)), "init_node_id": init_id(agent_id)}, "NO_EFFECT"
        )

    def fork(
        self,
        *,
        agent_id: str,
        branch_id: str,
        node_id: str,
        name: str,
        request_id: str,
        terminal_only: bool = False,
    ) -> ProviderResult:
        """从选定分支的节点派生另一个分支。"""
        if type(terminal_only) is not bool:
            raise CoreError("INVALID_ARGUMENT", "派生模式无效")
        self._core.action_chains.read_branch(agent_id, branch_id)
        if node_id == init_id(agent_id):
            if terminal_only:
                raise CoreError("INVALID_ARGUMENT", "逻辑起点不是已结算轮次的结尾")
            return self.create_branch(
                agent_id=agent_id,
                name=name,
                request_id=request_id,
            )
        value, changed = self._core.contexts.fork(
            agent_id,
            branch_id,
            node_id,
            name,
            request_id,
            terminal_only=terminal_only,
            checked=not terminal_only,
        )
        return _write_result((_branch_data(value), changed))

    def update_branch(
        self,
        *,
        agent_id: str,
        branch_id: str,
        name: str | None = None,
        expected_name: str | None = None,
        archive: bool = False,
    ) -> ProviderResult:
        """沿已核定作用域重命名或归档分支。"""
        if type(archive) is not bool:
            raise CoreError("INVALID_ARGUMENT", "分支更新模式无效")
        self._core.action_chains.read_branch(agent_id, branch_id)
        value, changed = self._core.contexts.update_branch(
            agent_id,
            branch_id,
            name=name,
            expected_name=expected_name,
            archive=archive,
        )
        return _write_result((_branch_data(value), changed))

    def configuration(
        self,
        *,
        agent_id: str,
        branch_id: str,
    ) -> ProviderResult:
        """读取所选分支当前的配置快照。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        return ProviderResult(self._core.contexts.configuration(agent_id, branch_id), "NO_EFFECT")

    def configure(
        self,
        *,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
        tool_selection: list[dict] | None = None,
        tool_policy_editable: bool = True,
    ) -> ProviderResult:
        """在指定分支提交新的执行配置。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        return _write_result(
            self._core.contexts.configure(
                agent_id,
                branch_id,
                expected_head,
                configuration,
                request_id,
                tool_selection=tool_selection,
                tool_policy_editable=tool_policy_editable,
            )
        )

    def compact_branch(
        self,
        *,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        request_id: str,
    ) -> ProviderResult:
        """在核对分支归属后受理指定链头的分支压缩。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        result = self._core.branch_compactions.submit(
            agent_id, branch_id, expected_head, request_id
        )
        if result[1] and self._execution is not None:
            self._execution.notify(agent_id)
        return _write_result(result)

    def branch_compaction_status(
        self,
        *,
        agent_id: str,
        branch_id: str,
        request_id: str | None = None,
    ) -> ProviderResult:
        """返回压缩请求及当前分支可见的摘要版本。"""
        self._core.action_chains.read_branch(agent_id, branch_id)
        value = self._core.branch_compactions.status(agent_id, branch_id, request_id)
        return ProviderResult(value, "NO_EFFECT")

    def abilities(
        self, *, project_id: str, agent_id: str, cursor: dict | None = None
    ) -> ProviderResult:
        """用现有能力目录和授权读面展示该 Agent 的能力。"""
        identifier(project_id, "项目标识")
        identifier(agent_id, "Agent 标识")
        self._sources.require(project_id, agent_id)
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
        self._sources.require(project_id, agent_id)
        result = self._abilities.invoke(action, {**arguments, "agent_id": agent_id})
        return ProviderResult(
            {**result.value, "changed": result.reported_effect == "EFFECT_OCCURRED"},
            result.reported_effect,
        )


def _message_room(project_id: str | None, room_id: str | None) -> RoomAddress | None:
    if room_id is None:
        return None
    if project_id is None:
        raise CoreError("INVALID_ARGUMENT", "Room 消息需要项目标识")
    return RoomAddress(project_id, room_id)


def _branch_data(value: dict) -> dict:
    return {name: item for name, item in value.items() if name != "agent_id"}


def _write_result(result: tuple[dict, bool]) -> ProviderResult:
    value, changed = result
    return ProviderResult(
        {**value, "changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT"
    )
