"""普通 Agent 的身份授权、管理、历史分页与轮次控制。"""

import json

from ghrah.entity import ActionOutcome, agent, management
from ghrah.entity.agent import AgentCaller
from ghrah.legacy.agents.service.action_chain import init_id
from ghrah.legacy.errors import CoreError
from ghrah.ports.agents import AgentCommandPort
from ghrah.ports.management import ManagedAgentPort
from ghrah.service.agents.control import control_turn

HISTORY_FRAGMENT_SIZE = 16_000
HISTORY_INLINE_LIMIT = 32_000


def _history_page(view: dict, offset: int) -> dict:
    # 长输入按 JSON 字符分页，避免隐式裁剪或超过 Kernel 单次载荷。
    content = json.dumps(view, ensure_ascii=True, allow_nan=False, sort_keys=True)
    if offset == 0 and len(content) <= HISTORY_INLINE_LIMIT:
        return view
    if offset >= len(content) or offset % HISTORY_FRAGMENT_SIZE:
        raise CoreError("INVALID_ARGUMENT", "历史正文偏移无效")
    end = offset + HISTORY_FRAGMENT_SIZE
    return {
        "through": view["through"],
        "offset": offset,
        "json_fragment": content[offset:end],
        "next_offset": end if end < len(content) else None,
    }


def _result(value: dict, changed: bool) -> ActionOutcome:
    return ActionOutcome(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")


class ManagedAgentService:
    """在调用领域操作前核对管理身份，完成回调单独核对授权和调用域。"""

    def __init__(self, runtime: ManagedAgentPort, commands: AgentCommandPort) -> None:
        self._runtime = runtime
        self._commands = commands

    def create(self, caller: AgentCaller, request: agent.AgentCreateDTO) -> ActionOutcome:
        """先核准初始授权与可见快照，再一次性创建。"""
        if (
            request.abilities or request.visible_abilities
        ) and "ability_grant" not in caller.permissions:
            raise CoreError("ACCESS_DENIED", "初始授权与能力快照需要能力授予权限")
        return _result(*self._runtime.create(caller.principal, **request.as_wire()))

    def creation_get(
        self, caller: AgentCaller, request: agent.AgentCreationGetDTO
    ) -> ActionOutcome:
        """只读查证原请求，拒绝越权和错配的请求号。"""
        if "agent_creation_get" not in caller.permissions:
            raise CoreError("ACCESS_DENIED", "缺少创建回执查询许可")
        receipt = self._runtime.creation_receipt(caller.principal, request.request_id)
        if not isinstance(receipt, dict) or receipt.get("request_id") != request.request_id:
            raise CoreError("INTERNAL_ERROR", "创建回执与查询编号不符")
        return ActionOutcome(receipt)

    def turn_completion(
        self, caller: AgentCaller, request: management.AgentTurnCompletionDTO
    ) -> ActionOutcome:
        """只接受获准的当前工具从原调用域发出的完成回调。"""
        if not caller.domain_id or "agent_turn_completion" not in caller.permissions:
            raise CoreError("ACCESS_DENIED", "缺少轮次完成动作许可或调用域")
        changed = self._runtime.turn_completion(
            caller.principal, caller.domain_id, request.address, request.summary
        )
        return _result({"accepted": True}, changed)

    def _history(self, caller: AgentCaller, read, request) -> ActionOutcome:
        self._runtime.require_owner(caller.principal, request.agent_id)
        arguments = dict(request.as_wire())
        offset = arguments.pop("offset", 0)
        if type(offset) is not int or offset < 0 or (offset and arguments.get("through") is None):
            raise CoreError("INVALID_ARGUMENT", "历史续页必须指定原提交位置和有效偏移")
        return ActionOutcome(_history_page(read(**arguments), offset))

    def get(self, caller: AgentCaller, request: agent.AgentGetDTO) -> ActionOutcome:
        """读取一个受管 Agent。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*self._runtime.get(**request.as_wire()))

    def configure(self, caller: AgentCaller, request: agent.AgentConfigureDTO) -> ActionOutcome:
        """修改 Agent 基础配置。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*self._runtime.configure(**request.as_wire()))

    def execution_configure(
        self, caller: AgentCaller, request: agent.AgentExecutionConfigureDTO
    ) -> ActionOutcome:
        """修改 Agent 执行配置。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*self._runtime.execution_configure(**request.as_wire()))

    def branch_create(
        self, caller: AgentCaller, request: agent.AgentBranchCreateDTO
    ) -> ActionOutcome:
        """为 Agent 创建分支。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        value, changed = self._commands.create_branch(**request.as_wire())
        return _result(
            {**value, "init_node_id": init_id(value["agent_id"]), "changed": changed}, changed
        )

    def branch_configuration(
        self, caller: AgentCaller, request: agent.AgentBranchConfigurationDTO
    ) -> ActionOutcome:
        """读取 Agent 分支配置。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*self._runtime.branch_configuration(**request.as_wire()))

    def branch_configure(
        self, caller: AgentCaller, request: agent.AgentBranchConfigureDTO
    ) -> ActionOutcome:
        """修改 Agent 分支配置。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*self._runtime.branch_configure(**request.as_wire()))

    def start(self, caller: AgentCaller, request: agent.AgentStartDTO) -> ActionOutcome:
        """启动一个受管 Agent。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*self._runtime.start(**request.as_wire()))

    async def stop(self, caller: AgentCaller, request: agent.AgentStopDTO) -> ActionOutcome:
        """停止一个受管 Agent。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*await self._runtime.stop(**request.as_wire()))

    def retire(self, caller: AgentCaller, request: agent.AgentRetireDTO) -> ActionOutcome:
        """退役一个受管 Agent。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return _result(*self._runtime.retire(**request.as_wire()))

    def history_events(
        self, caller: AgentCaller, request: management.AgentHistoryEventsDTO
    ) -> ActionOutcome:
        """查询历史事件。"""
        return self._history(caller, self._runtime.history_events, request)

    def history_iteration(
        self, caller: AgentCaller, request: management.AgentHistoryIterationDTO
    ) -> ActionOutcome:
        """查询历史迭代。"""
        return self._history(caller, self._runtime.history_iteration, request)

    def history_state(
        self, caller: AgentCaller, request: management.AgentHistoryStateDTO
    ) -> ActionOutcome:
        """查询历史状态。"""
        return self._history(caller, self._runtime.history_state, request)

    def history_turn(
        self, caller: AgentCaller, request: management.AgentHistoryTurnDTO
    ) -> ActionOutcome:
        """查询历史轮次。"""
        return self._history(caller, self._runtime.history_turn, request)

    def turn_abort(
        self, caller: AgentCaller, request: management.AgentTurnAbortDTO
    ) -> ActionOutcome:
        """终止轮次。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return control_turn(self._commands, "abort", project_scope=False, **request.as_wire())

    def turn_pause(
        self, caller: AgentCaller, request: management.AgentTurnPauseDTO
    ) -> ActionOutcome:
        """暂停轮次。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return control_turn(self._commands, "pause", project_scope=False, **request.as_wire())

    def turn_resume(
        self, caller: AgentCaller, request: management.AgentTurnResumeDTO
    ) -> ActionOutcome:
        """继续轮次。"""
        self._runtime.require_owner(caller.principal, request.agent_id)
        return control_turn(self._commands, "resume", project_scope=False, **request.as_wire())
