"""在派发工具前原子保存模型回执、可见内容及有序调用计划。"""

from ghrah.legacy.ability.records import BoundTool
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint, ToolCall
from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.agents.service.managed_tools import ManagedToolLedger
from ghrah.legacy.agents.service.model_receipts import select_receipt
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from ghrah.legacy.validation import identifier


def adopt_decision(
    usage: ModelUsage,
    chains: ActionChains,
    ledger: ManagedToolLedger,
    claim: DeliveryClaim,
    head: str,
    state: ExecutionCheckpoint,
    answer: str | ToolCall | MeteredReply,
    call_id: str,
    tools: tuple[BoundTool, ...],
    seen: set[str],
    *,
    managed: bool,
) -> str:
    """两个模型端口共用回执和工具账本。仅在事务成功后更新执行器的进度。"""
    calls = ()
    if isinstance(answer, MeteredReply) and answer.error is None:
        calls = answer.tool_calls
        if calls and (not managed or not tools):
            raise CoreError("ABILITY_DENIED", "模型未获得受管工具声明")
    elif isinstance(answer, ToolCall):
        if managed or not isinstance(answer.visible_text, str):
            raise CoreError("INVALID_MODEL_OUTPUT", "模型返回了无效的轮次动作")
        calls = (answer,)
    ids = {call.call_id for call in calls}
    if len(ids) != len(calls) or ids & seen:
        raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复")
    for call in calls:
        identifier(call.call_id, "工具调用标识")
    with transaction(ledger.db):
        select_receipt(ledger.db, claim, state.iterations, head, call_id, answer)
        node = usage.record_reply(chains, claim, head, answer, call_id)
        if calls:
            ledger.plan(
                claim,
                state.iterations + 1,
                calls,
                tools,
                state.endpoint_revision,
                decision_node_id=node,
            )
    seen.update(ids)
    return node
