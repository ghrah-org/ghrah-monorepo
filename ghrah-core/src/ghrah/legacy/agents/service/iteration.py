"""确定一次逻辑迭代的输入。新的物理尝试只能使用已经固定的清单。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from uuid import uuid4

from ghrah.legacy.agents.entity.turn_contracts import (
    ModelCandidate,
    ModelToolSupport,
    TurnAdmission,
)
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint, ToolCall, ToolResult
from ghrah.legacy.agents.service.branch_fork import check_inherited_tools
from ghrah.legacy.agents.service.branch_tools import default_bindings, require_selected_bindings
from ghrah.legacy.agents.service.configuration_updates import Update, adopt, pending
from ghrah.legacy.agents.service.managed_compaction import record_selection
from ghrah.legacy.agents.service.skill_catalog import bound_skills_message
from ghrah.legacy.agents.service.tool_projection import prepare_history
from ghrah.legacy.agents.service.turn_log import turn_log
from ghrah.legacy.chat.actor import Message, ModelError
from ghrah.legacy.communication.turn_control import require_head
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import read_snapshot, transaction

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


@dataclass(frozen=True, slots=True)
class Request:
    """一次待派发尝试的端口、声明和物理调用身份。"""

    model: ToolModel
    tools: tuple[BoundTool, ...]
    call_id: str


def initial_state(messages: MessageService, claim: DeliveryClaim) -> ExecutionCheckpoint:
    """恢复检查点或按领取基点构造首轮输入。"""
    if claim.checkpoint is not None:
        return ExecutionCheckpoint.decode(claim.checkpoint)
    config = claim.configuration.configuration
    inputs: list[ModelInput] = (
        [Message("system", config.system_prompt)] if config.system_prompt else []
    )
    prior, offset = messages.history_inputs(claim)
    start = len(inputs) + offset
    inputs.extend(prior)
    history = (start, len(inputs))
    inputs.append(claim.turn.message.prompt())
    return ExecutionCheckpoint(
        inputs, endpoint_revision=claim.endpoint_revision, uncompressed_history=history
    )


def _check_groups(inputs: list[ModelInput]) -> None:
    calls = []
    for item in inputs:
        if isinstance(item, ToolCall):
            calls.append(item.call_id)
        elif isinstance(item, ToolResult):
            if not calls or calls.pop(0) != item.call_id:
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具结果未按声明配对")
        elif calls:
            raise CoreError("INVALID_TOOL_SEQUENCE", "工具组之间不能插入消息")
    if calls:
        raise CoreError("INVALID_TOOL_SEQUENCE", "上一组调用尚未全部返回")


def _candidate(execution: TurnExecution, updates: tuple[Update, ...]) -> TurnExecution:
    claim, state = execution.claim, execution.state
    state = replace(state, inputs=list(state.inputs))
    if updates:
        cfg = updates[-1].configuration
        before = claim.configuration.configuration
        offset = int(bool(before.system_prompt))
        state.inputs[:offset] = [Message("system", cfg.system_prompt)] if cfg.system_prompt else []
        if state.uncompressed_history is not None:
            start, end = state.uncompressed_history
            delta = int(bool(cfg.system_prompt)) - offset
            state.uncompressed_history = (start + delta, end + delta)
        if (before.model_endpoint, before.model_options) != (cfg.model_endpoint, cfg.model_options):
            state.endpoint_revision = None
        snapshot = replace(claim.configuration, configuration=cfg, shared=False)
        claim = replace(claim, configuration=snapshot, endpoint_revision=state.endpoint_revision)
    return replace(execution, claim=claim, state=state)


def _decide(
    messages: MessageService,
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    managed: bool,
    supports: bool,
    *,
    changing: bool,
) -> DeliveryClaim:
    delivery = claim.turn.delivery
    config = claim.configuration.for_admission()
    if changing:
        require_selected_bindings(abilities, delivery.agent_id, config)
    evidence = None
    if managed and claim.endpoint_revision is not None:
        candidate = ModelCandidate(
            delivery.delivery_id, config.model_endpoint, config.model_options.tools
        )
        evidence = ModelToolSupport(candidate, claim.endpoint_revision, supports)
    policy = messages.tool_policies.decide(
        delivery.agent_id,
        delivery.delivery_id,
        config,
        plain=True,
        forced=TurnAdmission.EXCLUSIVE if delivery.exclusive else None,
        evidence=evidence,
        legacy=not managed,
    )
    if not delivery.exclusive and policy.exclusive:
        raise CoreError("TURN_ADMISSION_UNAVAILABLE", "当前共享槽位不能启用独占工具")
    return replace(claim, tool_policy=policy)


@dataclass(frozen=True, slots=True)
class Selection:
    """同一个读取视图中的配置版本、投递身份及两条序列的截止位置。"""

    updates: tuple[Update, ...]
    delivery_ids: tuple[str, ...]
    cutoff: int
    version: int


def _select(
    db: sqlite3.Connection, messages: MessageService, execution: TurnExecution, managed: bool
) -> tuple[TurnExecution, str, Selection | None]:
    claim, state = execution.claim, execution.state
    turn, branch = claim.turn.turn_id, claim.turn.delivery.branch_id
    with read_snapshot(db):
        saved = db.execute(
            "SELECT * FROM model_iterations WHERE turn_id=? AND iteration=?",
            (turn, state.iterations),
        ).fetchone()
        if saved:
            if bool(saved["managed"]) != managed or saved["state_node_id"] != execution.head:
                raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "无法复用原迭代的模型协议或状态")
            request_id = saved["request_id"]
            trial = replace(execution, state=ExecutionCheckpoint.decode(saved["checkpoint"]))
            if (
                trial.state.iterations != state.iterations
                or trial.state.endpoint_revision != claim.endpoint_revision
            ):
                raise CoreError("CHECKPOINT_UNAVAILABLE", "固定输入与模型修订不一致")
            _check_groups(trial.state.inputs)
            return trial, request_id, None
        _check_groups(state.inputs)
        request_id = uuid4().hex
        updates = pending(db, branch)
        trial = _candidate(execution, updates)
        extras = messages.supplements(claim)
        delivery_ids = tuple(item.delivery.delivery_id for item in extras)
        trial.state.inputs.extend(item.message.prompt() for item in extras)
        cutoff = db.execute(
            "SELECT max(sequence) FROM deliveries WHERE branch_id=?", (branch,)
        ).fetchone()[0]
        version = db.execute(
            "SELECT coalesce(max(sequence),0) FROM branch_configuration_updates WHERE branch_id=?",
            (branch,),
        ).fetchone()[0]

        return trial, request_id, Selection(updates, delivery_ids, cutoff, version)


def _record(
    db: sqlite3.Connection,
    messages: MessageService,
    abilities: AbilityAccess,
    budget: TurnBudget,
    trial: TurnExecution,
    request: Request,
    request_id: str,
    selection: Selection,
    managed: bool,
) -> str:
    claim, state, head = trial.claim, trial.state, trial.head
    turn, branch = claim.turn.turn_id, claim.turn.delivery.branch_id
    policy = claim.tool_policy
    assert policy is not None
    updates, delivery_ids = selection.updates, selection.delivery_ids
    snapshot = claim.configuration
    original_source = snapshot.source_node_id
    agent = claim.run.agent_id
    chains = messages.action_chains
    if updates:
        snapshot = adopt(db, chains, agent, branch, head, updates)
    elif (
        not snapshot.shared
        and snapshot.configuration.tool_mode == "inherit"
        and default_bindings(abilities, agent) != chains.configuration(agent, branch).defaults
    ):
        node = chains.nodes.append(agent, branch, head, "configuration_changed")
        snapshot = chains.configurations.record(branch, node, snapshot.configuration)
    if snapshot is not claim.configuration:
        trial.claim = claim = replace(claim, configuration=snapshot)
        head = snapshot.head_node_id
    elif not state.iterations and claim.checkpoint is None:
        check_inherited_tools(abilities, claim, request.tools, managed=managed)
    confirm = getattr(request.model, "bind_iteration", None)
    if callable(confirm):
        confirm(claim)
        if snapshot.source_node_id != original_source:
            budget.check(
                request.model.measure_input(state.model_inputs(), request.tools, request.call_id)
            )
    if delivery_ids:
        head = messages.consume_supplements(
            claim, delivery_ids, iteration=state.iterations, expected_head=head
        )
    messages.tool_policies.record(turn, claim.configuration, policy, iteration=state.iterations)
    ids = (() if state.iterations else (claim.turn.delivery.delivery_id,)) + delivery_ids
    db.execute(
        """INSERT INTO model_iterations VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            turn,
            state.iterations,
            request_id,
            trial.head,
            head,
            selection.cutoff,
            selection.version,
            json.dumps(ids),
            state.encode(),
            managed,
        ),
    )
    return head


async def prepare_request(
    db: sqlite3.Connection,
    messages: MessageService,
    abilities: AbilityAccess,
    budget: TurnBudget,
    execution: TurnExecution,
    model: ToolModel,
    signal: TurnSignal,
    *,
    managed: bool,
) -> Request | None:
    """预检一次有序前缀，原子固定后才允许向模型端口派发。"""
    call_id = uuid4().hex
    trial, request_id, selection = _select(db, messages, execution, managed)
    changing = selection is not None and bool(selection.updates)
    state, claim = trial.state, trial.claim
    turn, branch = claim.turn.turn_id, claim.turn.delivery.branch_id
    limit = claim.configuration.configuration.max_iterations
    if limit >= 0 and state.iterations >= limit:
        turn_log.turn_budget_exhausted(turn, state.iterations)
        raise CoreError("TURN_BUDGET_EXHAUSTED", "轮次已用尽迭代预算")
    bind = getattr(model, "for_claim", None)
    if callable(bind):
        model = bind(claim)
    prepare = getattr(model, "prepare", None)
    if callable(prepare):
        expected = state.endpoint_revision
        revision = await signal.work(prepare(expected))
        if expected is not None and revision != expected:
            raise ModelError("MODEL_CONFIGURATION_UNAVAILABLE")
        state.endpoint_revision = revision
    supports = getattr(model, "supports_tool_calls", False) is True
    claim = replace(claim, endpoint_revision=state.endpoint_revision)
    if (
        managed
        and not changing
        and claim.tool_policy
        and claim.tool_policy.supports_tool_calls not in (None, supports)
    ):
        raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "模型端点的工具能力与已确认的修订不符")
    refresh = selection is not None and not claim.configuration.shared
    if refresh:
        claim = _decide(messages, abilities, claim, managed, supports, changing=changing)
        resolved = claim.tool_policy
    policy = claim.tool_policy
    if policy is None:
        raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "缺少工具声明快照")
    tools = policy.managed if managed else policy.legacy
    if selection is not None:
        prepare_history(
            state, structured=not managed or (supports and claim.turn.delivery.exclusive)
        )
    if managed:
        if (
            selection is None
            and policy.supports_large_reply
            and not getattr(model, "supports_large_reply", False)
        ):
            raise ModelError("MODEL_CONFIGURATION_UNAVAILABLE")
        if not supports and any(isinstance(item, ToolCall) for item in state.inputs):
            raise ModelError("MODEL_TOOLS_UNSUPPORTED")
        if policy.supports_tool_calls not in (None, supports) or (tools and not supports):
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "模型工具能力与预检不一致")
    policy = policy.model_copy(
        update={
            "endpoint_revision": state.endpoint_revision,
            "supports_tool_calls": supports if managed else policy.supports_tool_calls,
            "supports_large_reply": getattr(model, "supports_large_reply", False) is True,
        }
    )
    trial.claim = claim = replace(claim, tool_policy=policy)
    if selection is not None:
        reminder = bound_skills_message(abilities, claim.run.agent_id)
        state.skill_prompt = reminder.text if reminder else None
    else:
        reminder = Message("user", state.skill_prompt) if state.skill_prompt else None
    fold_bytes = await budget.prepare(
        trial,
        model,
        signal,
        tools,
        call_id,
        managed=managed,
        reminder=reminder,
        frozen=selection is None,
        changing=changing,
    )
    if selection is not None:
        policy = policy.model_copy(update={"payload_fold_bytes": fold_bytes})
        trial.claim = claim = replace(claim, tool_policy=policy)
    # 文本自动压缩有独立的提交，后续暂停或失败也要使用压缩后的头。
    execution.head = trial.head
    head = trial.head
    request = Request(model, tools, call_id)
    with transaction(db):
        if messages.require_claim(claim).delivery.pause_mode:
            return None
        require_head(db, branch, head)
        if selection is not None:
            if refresh:
                verified = _decide(
                    messages, abilities, claim, managed, supports, changing=changing
                ).tool_policy
                if verified != resolved:
                    raise CoreError("ABILITY_DENIED", "预检期间工具声明或授权发生变化")
            if bound_skills_message(abilities, claim.run.agent_id) != reminder:
                raise CoreError("ABILITY_DENIED", "预检期间技能授权或正文发生变化")
            head = _record(
                db, messages, abilities, budget, trial, request, request_id, selection, managed
            )
            claim = trial.claim
        db.execute(
            "INSERT INTO model_attempts VALUES (?,?,?,?,'prepared')",
            (call_id, request_id, claim.run.instance_id, claim.turn.delivery.execution_generation),
        )
        messages.action_chains.step(claim, "model_requested", call_id=call_id, expected_head=head)
        record_selection(db, turn, call_id, state.replacements)
    execution.claim, execution.state, execution.head = claim, state, head
    await asyncio.sleep(0)
    with transaction(db):
        if messages.require_claim(claim).delivery.pause_mode:
            return None
        require_head(db, branch, head)
        db.execute("UPDATE model_attempts SET status='dispatched' WHERE call_id=?", (call_id,))
    return request
