"""把模型端口的实际派发与已到达回执的恢复放在同一入口。"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import TYPE_CHECKING

from ghrah.agents.iteration import Request, prepare_request
from ghrah.agents.model_receipts import Answer, pending, receive
from ghrah.agents.turn_signal import HardPauseError as _HardPauseError
from ghrah.chat.actor import ModelError
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction

if TYPE_CHECKING:
    from ghrah.ability.access import AbilityAccess
    from ghrah.ability.records import BoundTool
    from ghrah.agents.turn_budget import TurnBudget
    from ghrah.agents.turn_executor import ToolModel, TurnSignal, _Execution
    from ghrah.agents.turn_state import ModelInput
    from ghrah.communication.records import DeliveryClaim
    from ghrah.communication.service import MessageService


async def next_reply(
    db: sqlite3.Connection,
    messages: MessageService,
    abilities: AbilityAccess,
    budget: TurnBudget,
    execution: _Execution,
    model: ToolModel,
    signal: TurnSignal,
    *,
    managed: bool,
) -> tuple[Request, Answer] | None:
    """先读原请求的待采用回执。只有尚无结果时才准备新的尝试。"""
    claim, state = execution.claim, execution.state
    saved = pending(db, claim, state.iterations, execution.head, managed=managed)
    if saved:
        policy = claim.tool_policy
        if not policy:
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "缺少原迭代的工具快照")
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
                _model_step(request.model, state.model_inputs(), tools, call_id)
            )
        except ModelError as exc:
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
            raise

        receive(db, claim, call_id, answer)
        return request, answer


async def _model_step(
    model: ToolModel, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
) -> Answer:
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
    execution: _Execution,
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
