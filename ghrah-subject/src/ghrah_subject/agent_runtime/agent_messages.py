"""从已领取轮次写入 Project Agent 定向消息。"""

from ghrah.agents.directory import AgentRun
from ghrah.communication.records import BranchTarget, MessageKind
from ghrah.communication.submission import Submission
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.provider import ProviderResult

from .room_messages import receipt_result, turn_wire


class AgentMessages:
    """受信 Subject 已核定 Project 归属，Core 核对实例与分支。"""

    def __init__(self, core: Core) -> None:
        self._core = core

    def send(
        self,
        *,
        project_id: str,
        agent_id: str,
        instance_id: str,
        target_agent_id: str,
        branch_id: str,
        request_id: str,
        text: str,
        kind: str,
        allow_new: bool,
    ) -> ProviderResult:
        """从当前活跃领取确定来源，只向同项目的独立分支发信。"""
        if type(allow_new) is not bool or kind not in ("request", "notification"):
            raise CoreError("INVALID_ARGUMENT", "定向消息的类型或准入参数无效")
        self._core.agents.project_agent(project_id, agent_id)
        self._core.agents.project_agent(project_id, target_agent_id)
        target = BranchTarget(target_agent_id, branch_id)
        session_id = self._core.messages.branch_session_id(target)
        if self._core.agents.session(target_agent_id, session_id).room_scope is not None:
            raise CoreError("BRANCH_NOT_FOUND", "定向消息目标须为 Project 内的独立分支")
        claim = self._core.messages.processing_claim(AgentRun(agent_id, instance_id))
        if claim is None:
            raise CoreError("STALE_DELIVERY", "发信需要当前实例已领取的轮次")
        receipt = self._core.messages.send_from(
            claim,
            (target,),
            Submission(request_id, text),
            kind=MessageKind(kind),
            allow_new=allow_new,
        )
        return receipt_result(receipt, request_id)

    def get(
        self, *, project_id: str, agent_id: str, instance_id: str, message_id: str
    ) -> ProviderResult:
        """由活动实例按消息标识读取本 Agent 的持久回执。"""
        self._core.agents.project_agent(project_id, agent_id)
        turns = self._core.messages.sent_message(AgentRun(agent_id, instance_id), message_id)
        return ProviderResult({"turns": [turn_wire(turn) for turn in turns]}, "NO_EFFECT")
