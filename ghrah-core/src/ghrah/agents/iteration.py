"""在预算预检后把本次实际采用的补充与模型请求一起提交。"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING
from uuid import uuid4

from ghrah.agents.branch_fork import check_inherited_tools
from ghrah.agents.managed_compaction import record_selection
from ghrah.persistence.database import transaction

if TYPE_CHECKING:
    from ghrah.ability.access import AbilityAccess
    from ghrah.ability.records import BoundTool
    from ghrah.agents.turn_budget import TurnBudget
    from ghrah.agents.turn_executor import ToolModel, TurnSignal, _Execution
    from ghrah.communication.service import MessageService


async def prepare_request(
    db: sqlite3.Connection,
    messages: MessageService,
    abilities: AbilityAccess,
    budget: TurnBudget,
    execution: _Execution,
    model: ToolModel,
    signal: TurnSignal,
    tools: tuple[BoundTool, ...],
    *,
    managed: bool,
) -> str | None:
    """按一次读取的顺序预检，暂停或提交失败时从检查点移除未采用的输入。"""
    claim, state = execution.claim, execution.state
    call_id = uuid4().hex
    extras = messages.supplements(claim)
    state.inputs.extend(item.message.prompt() for item in extras)
    committed = False
    try:
        if managed or extras or (state.iterations == 0 and not tools):
            await budget.prepare(execution, model, signal, tools, call_id, managed=managed)
        if not state.iterations and claim.checkpoint is None:
            check_inherited_tools(abilities, claim, tools, managed=managed)
        with transaction(db):
            if messages.require_claim(claim).delivery.pause_mode:
                return None
            head = execution.head
            if extras:
                head = messages.consume_supplements(
                    claim,
                    tuple(item.delivery.delivery_id for item in extras),
                    iteration=state.iterations,
                    expected_head=head,
                )
            head = messages.action_chains.step(
                claim,
                "model_requested",
                call_id=call_id,
                expected_head=head,
            )
            record_selection(db, claim.turn.turn_id, call_id, state.replacements)
        execution.head = head
        committed = True
        return call_id
    finally:
        if extras and not committed:
            del state.inputs[-len(extras) :]
