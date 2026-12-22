"""把模型端口的实际派发与已到达回执的恢复放在同一入口。"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import TYPE_CHECKING

from ghrah.legacy.agents.service.iteration import Request, prepare_request
from ghrah.legacy.agents.service.model_receipts import Answer, pending, receive
from ghrah.legacy.agents.service.turn_log import turn_log
from ghrah.legacy.agents.service.turn_signal import HardPauseError as _HardPauseError
from ghrah.legacy.chat.actor import ModelError
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction

if TYPE_CHECKING:
    from ghrah.legacy.ability.access import AbilityAccess
    from ghrah.legacy.ability.records import BoundTool
    from ghrah.legacy.agents.entity.execution import TurnExecution
    from ghrah.legacy.agents.entity.turn_state import ModelInput
    from ghrah.legacy.agents.service.ports import ToolModel
    from ghrah.legacy.agents.service.turn_budget import TurnBudget
    from ghrah.legacy.agents.service.turn_signal import TurnSignal
    from ghrah.legacy.communication.records import DeliveryClaim
    from ghrah.legacy.communication.service import MessageService


async def next_reply(
    db: sqlite3.Connection,
    messages: MessageService,
    abilities: AbilityAccess,
    budget: TurnBudget,
    execution: TurnExecution,
    model: ToolModel,
    signal: TurnSignal,
    *,
    managed: bool,
) -> tuple[Request, Answer] | None:
    """先读原请求的待采用回执。只有尚无结果时才准备新的尝试。"""
    claim, state = execution.claim, execution.state
    turn_id = claim.turn.turn_id
    saved = pending(db, claim, state.iterations, execution.head, managed=managed)
    if saved:
        policy = claim.tool_policy
        if not policy:
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "缺少原迭代的工具快照")
        turn_log.model_restored(turn_id, saved[0])
        return Request(model, policy.managed if managed else policy.legacy, saved[0]), saved[1]
    retried = False
    while True:
        request = await prepare_request(
            db,
            messages,
            abilities,
            budget,
            execution,
            model,
            signal,
            managed=managed,
        )
        if request is None:
            return None
        claim, state = execution.claim, execution.state
        call_id, tools = request.call_id, request.tools
        try:
            answer = await signal.work(
                _model_step(request.model, state.model_inputs(), tools, call_id, turn_id, retried)
            )
        except ModelError as exc:
            turn_log.model_request_failed(turn_id, call_id, exc.code)
            execution.head = messages.action_chains.step(
                claim,
                "model_replied",
                expected_head=execution.head,
                call_id=call_id,
                error_code=exc.code,
            )
            if exc.code == "MODEL_CONNECTION_LOST" and not retried:
                retried = True
                continue
            raise
        except _HardPauseError, asyncio.CancelledError:
            with transaction(db):
                db.execute(
                    "UPDATE model_attempts SET status='interrupted' WHERE call_id=?", (call_id,)
                )
            turn_log.model_interrupted(turn_id, call_id)
            raise

        try:
            receive(db, claim, call_id, answer)
        except CoreError as exc:
            turn_log.model_receipt_error(turn_id, call_id, exc.code)
            raise
        turn_log.model_received(turn_id, call_id, answer)
        return request, answer


async def _model_step(
    model: ToolModel,
    inputs: tuple[ModelInput, ...],
    tools: tuple[BoundTool, ...],
    call_id: str,
    turn_id: str,
    retry: bool,
) -> Answer:
    # 取消可能早于协程起步，只有进入端口的尝试才记为发送。
    turn_log.context(turn_id, inputs)
    turn_log.tools(turn_id, tools)
    turn_log.model_requested(
        turn_id, call_id, tool_count=len(tools), message_count=len(inputs), retry=retry
    )
    try:
        step_for_turn = getattr(model, "step_for_turn", None)
        if callable(step_for_turn):
            return await step_for_turn(inputs, tools, call_id)
        return await model.step(inputs, tools)
    except ModelError:
        raise
    except ConnectionError as exc:
        raise ModelError("MODEL_CONNECTION_LOST") from exc
    except Exception as exc:
        raise ModelError("MODEL_FAILED") from exc


def check_resume(
    db: sqlite3.Connection,
    abilities: AbilityAccess,
    execution: TurnExecution,
    model: ToolModel,
    *,
    managed: bool,
) -> None:
    """续跑先核对原工具协议，已有最终文本仍要检查对话资格。"""
    claim = execution.claim
    if claim.checkpoint is None:
        return
    original = db.execute(
        """SELECT managed FROM model_iterations
        WHERE turn_id=? ORDER BY iteration DESC LIMIT 1""",
        (claim.turn.turn_id,),
    ).fetchone()
    if original and bool(original[0]) != managed:
        raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "原轮次的模型工具协议已改变")
    policy = claim.tool_policy
    if execution.state.reply is not None or (
        policy and not (policy.managed if managed else policy.legacy)
    ):
        require_conversation(abilities, claim, model)


def require_conversation(abilities: AbilityAccess, claim: DeliveryClaim, model: ToolModel) -> None:
    """复核端口和当前受权范围是否允许对话。"""
    policy = claim.tool_policy
    allowed = (
        abilities.allows_conversation(claim.run)
        if policy is None
        else any(
            abilities.conversation_available(ref)
            and abilities.explain(claim.run.agent_id, ref).allowed
            for ref in policy.conversation
        )
    )
    if getattr(model, "supports_conversation", False) is not True or not allowed:
        raise CoreError("CONVERSATION_UNAVAILABLE", "当前轮次未启用纯文本对话")
