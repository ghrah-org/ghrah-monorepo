"""Project Agent 执行链管理服务：分支命令、轮次控制与实例能力成员更新。"""

from typing import Any, cast

from ghrah.entity.common import ActionOutcome
from ghrah.legacy.agents.service.action_chain import init_id
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from ghrah.ports.agents import (
    AgentAbilityPort,
    AgentCommandPort,
    ControlOperation,
)
from ghrah.service.agents.queries import AgentChainQueryService
from ghrah.service.agents.views import (
    PAGE_SIZE,
    branch_data,
    message_room,
    turn_control_wire,
    turn_wire,
)


class AgentManagerService:
    """编配执行链管理命令并转发读面；不直接访问持久化、调度器或能力目录。"""

    def __init__(
        self,
        *,
        queries: AgentChainQueryService,
        commands: AgentCommandPort,
        abilities: AgentAbilityPort,
    ) -> None:
        """注入链读面服务、命令写入端口与实例成员端口。"""
        self._queries = queries
        self._commands = commands
        self._abilities = abilities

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
    ) -> ActionOutcome:
        """以原轮次的 Project、Room 和分支归属限定精确控制请求。"""
        self._commands.require_branch(agent_id, branch_id)
        scope = message_room(project_id, room_id)
        if (
            action == "pause"
            and turn_id is None
            and (delivery_id is instance_id is request_id is mode is None and generation == 0)
        ):
            current = self._commands.active_control_turn(agent_id, branch_id)
            value = (
                turn_control_wire(current)
                if current is not None and (scope is None or current.message.room == scope)
                else {"state": "idle"}
            )
            return ActionOutcome({**value, "changed": False})
        if not isinstance(turn_id, str) or not isinstance(delivery_id, str) or request_id is None:
            raise CoreError("INVALID_ARGUMENT", "轮次控制需要准确的轮次、投递和请求标识")
        if (action == "pause" and mode not in ("soft", "hard")) or (
            action != "pause" and mode is not None
        ):
            raise CoreError("INVALID_ARGUMENT", "轮次暂停模式无效")
        turn = self._commands.turn(agent_id, turn_id)
        room = turn.message.room
        if turn.delivery.branch_id != branch_id or (scope is not None and room != scope):
            raise CoreError("TURN_NOT_FOUND", "轮次不属于指定的 Project、Room 和分支")
        operation = cast(ControlOperation, mode if mode in ("soft", "hard") else action)
        updated, changed = self._commands.request_control(
            agent_id,
            branch_id=branch_id,
            turn_id=turn_id,
            delivery_id=delivery_id,
            generation=generation,
            request_id=request_id,
            instance_id=instance_id,
            operation=operation,
        )
        return _write(turn_wire(updated), changed)

    def branches(
        self,
        *,
        agent_id: str,
        cursor: str | None = None,
        order: str = "id",
    ) -> ActionOutcome:
        """按 Agent 分页列出分支及链头。"""
        return self._queries.branches(agent_id=agent_id, cursor=cursor, order=order)

    def history(
        self,
        *,
        agent_id: str,
        branch_id: str,
        before: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> ActionOutcome:
        """使用十进制游标倒序读取有界节点页。"""
        return self._queries.history(
            agent_id=agent_id, branch_id=branch_id, before=before, limit=limit
        )

    def topology(self, *, agent_id: str, branches: list) -> ActionOutcome:
        """按 Agent 和分支读取有限的真实祖先路径。"""
        return self._queries.topology(agent_id=agent_id, branches=branches)

    def turn(
        self,
        *,
        project_id: str | None = None,
        agent_id: str,
        branch_id: str,
        turn_id: str,
        room_id: str | None = None,
        before_step: str | None = None,
    ) -> ActionOutcome:
        """读取所选分支上的轮次、触发消息、工具进度与有界执行步骤。"""
        return self._queries.turn(
            agent_id=agent_id,
            branch_id=branch_id,
            turn_id=turn_id,
            project_id=project_id,
            room_id=room_id,
            before_step=before_step,
        )

    def node(
        self,
        *,
        agent_id: str,
        node_id: str,
        branch_id: str,
        diagnostic_after: int = 0,
    ) -> ActionOutcome:
        """读取目标分支内节点的执行引用和错误回执。"""
        return self._queries.node(
            agent_id=agent_id,
            node_id=node_id,
            branch_id=branch_id,
            diagnostic_after=diagnostic_after,
        )

    def default_branch(self, *, agent_id: str, branch_id: str | None = None) -> ActionOutcome:
        """读取默认分支或核对指定分支的归属、写入状态与 Head。"""
        return self._queries.default_branch(agent_id=agent_id, branch_id=branch_id)

    def fork(
        self,
        *,
        agent_id: str,
        branch_id: str,
        node_id: str,
        name: str,
        request_id: str,
        terminal_only: bool = False,
    ) -> ActionOutcome:
        """从选定分支的节点派生另一个分支。"""
        if type(terminal_only) is not bool:
            raise CoreError("INVALID_ARGUMENT", "派生模式无效")
        self._commands.require_branch(agent_id, branch_id)
        if node_id == init_id(agent_id):
            if terminal_only:
                raise CoreError("INVALID_ARGUMENT", "逻辑起点不是已结算轮次的结尾")
            value, changed = self._commands.create_branch(
                agent_id, name=name, request_id=request_id
            )
            return _write(
                {**branch_data(value), "init_node_id": init_id(agent_id)},
                changed,
            )
        value, changed = self._commands.fork(
            agent_id,
            branch_id=branch_id,
            node_id=node_id,
            name=name,
            request_id=request_id,
            terminal_only=terminal_only,
        )
        return _write(branch_data(value), changed)

    def update_branch(
        self,
        *,
        agent_id: str,
        branch_id: str,
        name: str | None = None,
        expected_name: str | None = None,
        archive: bool = False,
    ) -> ActionOutcome:
        """沿已核定作用域重命名或归档分支。"""
        if type(archive) is not bool:
            raise CoreError("INVALID_ARGUMENT", "分支更新模式无效")
        self._commands.require_branch(agent_id, branch_id)
        value, changed = self._commands.update_branch(
            agent_id,
            branch_id=branch_id,
            name=name,
            expected_name=expected_name,
            archive=archive,
        )
        return _write(branch_data(value), changed)

    def configuration(self, *, agent_id: str, branch_id: str) -> ActionOutcome:
        """读取所选分支当前的配置快照。"""
        return self._queries.configuration(agent_id=agent_id, branch_id=branch_id)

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
    ) -> ActionOutcome:
        """在指定分支提交新的执行配置。"""
        self._commands.require_branch(agent_id, branch_id)
        value, changed = self._commands.configure(
            agent_id,
            branch_id=branch_id,
            expected_head=expected_head,
            configuration=configuration,
            request_id=request_id,
            tool_selection=tool_selection,
            tool_policy_editable=tool_policy_editable,
        )
        return _write(value, changed)

    def compact_branch(
        self,
        *,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        request_id: str,
    ) -> ActionOutcome:
        """在核对分支归属后受理指定链头的分支压缩。"""
        self._commands.require_branch(agent_id, branch_id)
        value, changed = self._commands.submit_compaction(
            agent_id,
            branch_id=branch_id,
            expected_head=expected_head,
            request_id=request_id,
        )
        if changed:
            self._commands.notify(agent_id)
        return _write(value, changed)

    def branch_compaction_status(
        self,
        *,
        agent_id: str,
        branch_id: str,
        request_id: str | None = None,
    ) -> ActionOutcome:
        """返回压缩请求及当前分支可见的摘要版本。"""
        self._commands.require_branch(agent_id, branch_id)
        value = self._commands.compaction_status(
            agent_id, branch_id=branch_id, request_id=request_id
        )
        return ActionOutcome(value)

    def abilities(self, *, agent_id: str, cursor: dict | None = None) -> ActionOutcome:
        """展示实例成员池的当前版本、可见与绑定状态。"""
        identifier(agent_id, "Agent 标识")
        return self._abilities.list_members(agent_id)

    def agent_ability_update_members(self, *, agent_id: str, members: list) -> ActionOutcome:
        """整体更新实例成员池；成员绑定只写入 agent_instances.members。"""
        identifier(agent_id, "Agent 标识")
        outcome = self._abilities.update_members(agent_id, members)
        return ActionOutcome(
            {**outcome.value, "changed": outcome.effect == "EFFECT_OCCURRED"},
            outcome.effect,
        )


def _write(value: dict[str, Any], changed: bool) -> ActionOutcome:
    """把写操作的原始变化标记投影为稳定读面字段与效果信封。"""
    return ActionOutcome(
        {**value, "changed": changed},
        "EFFECT_OCCURRED" if changed else "NO_EFFECT",
    )
