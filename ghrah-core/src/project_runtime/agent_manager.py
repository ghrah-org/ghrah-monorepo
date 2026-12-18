"""Core 的 Project Agent 执行链旧管理入口：读取委托服务，保留写入与能力操作。"""

from functools import partial

from ability_management.ability_api import AbilityApi
from adapters.agents import AgentChainQueryAdapter
from entity.common import ActionOutcome
from ghrah_kernel.provider import ProviderResult
from legacy.agents.service.action_chain import init_id
from legacy.agents.service.scheduler import AgentScheduler
from legacy.communication.records import (
    BranchTarget,
    TurnControlCommand,
)
from legacy.communication.turn_control import ControlAction
from legacy.core import Core
from legacy.errors import CoreError
from legacy.validation import identifier
from service.agents import AgentChainQueryService
from service.agents.views import (
    PAGE_SIZE,
    branch_data,
    message_room,
    turn_control_wire,
    turn_wire,
)

from project_runtime.manager_contract import (
    ABILITY_LIST,
    ABILITY_UPDATE_MEMBERS,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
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


class AgentManager:
    """复用 Core 链读取与 Ability 权威，读取走应用服务并核定项目作用域。"""

    def __init__(
        self,
        core: Core,
        abilities: AbilityApi,
        execution: AgentScheduler | None,
        queries: AgentChainQueryService | None = None,
    ) -> None:
        self._core, self._abilities, self._execution = core, abilities, execution
        self._queries = queries or AgentChainQueryService(AgentChainQueryAdapter(core))

    def handlers(self) -> dict:
        """登记管理读面与已存在的能力管理操作。"""
        return {
            CHAIN_BRANCHES: self.branches,
            CHAIN_HISTORY: self.history,
            CHAIN_NODE: self.node,
            CHAIN_TOPOLOGY: self.topology,
            CHAIN_TURN: self.turn,
            CHAIN_FORK: self.fork,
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
            ABILITY_UPDATE_MEMBERS: self.agent_ability_update_members,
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
        scope = message_room(project_id, room_id)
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
        return _query_result(self._queries.branches(agent_id=agent_id, cursor=cursor, order=order))

    def history(
        self,
        *,
        agent_id: str,
        branch_id: str,
        before: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> ProviderResult:
        """使用十进制游标倒序读取有界节点页。"""
        return _query_result(
            self._queries.history(
                agent_id=agent_id, branch_id=branch_id, before=before, limit=limit
            )
        )

    def topology(self, *, agent_id: str, branches: list) -> ProviderResult:
        """按 Agent 和分支读取有限的真实祖先路径。"""
        return _query_result(self._queries.topology(agent_id=agent_id, branches=branches))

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
        return _query_result(
            self._queries.turn(
                agent_id=agent_id,
                branch_id=branch_id,
                turn_id=turn_id,
                project_id=project_id,
                room_id=room_id,
                before_step=before_step,
            )
        )

    def node(
        self,
        *,
        agent_id: str,
        node_id: str,
        branch_id: str,
        diagnostic_after: int = 0,
    ) -> ProviderResult:
        """读取目标分支内节点的执行引用和错误回执。"""
        return _query_result(
            self._queries.node(
                agent_id=agent_id,
                node_id=node_id,
                branch_id=branch_id,
                diagnostic_after=diagnostic_after,
            )
        )

    def default_branch(self, *, agent_id: str, branch_id: str | None = None) -> ProviderResult:
        """读取默认分支或核对指定分支的归属、写入状态与 Head。"""
        return _query_result(self._queries.default_branch(agent_id=agent_id, branch_id=branch_id))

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
            value, changed = self._core.contexts.create_branch(agent_id, name, request_id)
            return _write_result(
                ({**branch_data(value), "init_node_id": init_id(agent_id)}, changed)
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
        return _write_result((branch_data(value), changed))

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
        return _write_result((branch_data(value), changed))

    def configuration(
        self,
        *,
        agent_id: str,
        branch_id: str,
    ) -> ProviderResult:
        """读取所选分支当前的配置快照。"""
        return _query_result(self._queries.configuration(agent_id=agent_id, branch_id=branch_id))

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

    def abilities(self, *, agent_id: str, cursor: dict | None = None) -> ProviderResult:
        """展示实例成员池的当前版本、可见与绑定状态。"""
        identifier(agent_id, "Agent 标识")
        result = self._abilities.list_instance_members(agent_id=agent_id)
        return ProviderResult(result.value, result.reported_effect)

    def agent_ability_update_members(self, *, agent_id: str, members: list) -> ProviderResult:
        """整体更新实例成员池；成员绑定只写入 agent_instances.members。"""
        identifier(agent_id, "Agent 标识")
        result = self._abilities.agent_ability_update_members(agent_id=agent_id, members=members)
        return ProviderResult(
            {**result.value, "changed": result.reported_effect == "EFFECT_OCCURRED"},
            result.reported_effect,
        )


def _query_result(result: ActionOutcome) -> ProviderResult:
    """把读面应用服务的中性结果信封适配为旧 Provider 结果。"""
    return ProviderResult(result.value, result.effect)


def _write_result(result: tuple[dict, bool]) -> ProviderResult:
    value, changed = result
    return ProviderResult(
        {**value, "changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT"
    )
