"""受管对话的工具选择与持久调用记录。"""

import json
import sqlite3
from dataclasses import dataclass

from ghrah.ability.records import (
    BoundTool,
    JsonValue,
    ToolRef,
    encode_tool_json,
)
from ghrah.ability.system_entries import (
    CONFIGURATION_ACTIONS,
    EXECUTE_TOOL,
    LOAD_SKILL,
    RUN_SCRIPT,
    exact_ref,
    generic_target,
)
from ghrah.agents.turn_state import ToolCall
from ghrah.communication.records import DeliveryClaim
from ghrah.communication.turn_control import require_claim
from ghrah.errors import CoreError
from ghrah.persistence.database import write_scope
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.exceptions import Unresolvable


@dataclass(frozen=True, slots=True)
class LogicalToolCall:
    """一次响应内的逻辑工具位置与执行状态。"""

    step: int
    position: int
    call: ToolCall
    binding_id: str | None
    target_ref: ToolRef | None
    state: str
    value: JsonValue


class ManagedToolLedger:
    """在执行前持久化模型的完整有序批次，并用领取代次约束推进。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def plan(
        self,
        claim: DeliveryClaim,
        model_step: int,
        calls: tuple[ToolCall, ...],
        tools: tuple[BoundTool, ...],
        endpoint_revision: str | None,
        *,
        decision_node_id: str,
    ) -> None:
        """原子登记整个模型响应及其声明时的绑定身份。"""
        bindings = {tool.name: tool for tool in tools}
        delivery = claim.turn.delivery
        with write_scope(self.db):
            require_claim(self.db, claim)
            if (
                self.db.execute(
                    """SELECT 1 FROM agent_events e JOIN action_chain_branches b USING (branch_id)
                   WHERE e.turn_id=? AND e.node_id=? AND e.kind='model_replied'
                     AND e.node_id=b.head_node_id AND e.execution_generation=?""",
                    (claim.turn.turn_id, decision_node_id, delivery.execution_generation),
                ).fetchone()
                is None
            ):
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具计划缺少当前轮次的模型决定")
            self.db.executemany(
                """INSERT INTO managed_tool_calls (
                       turn_id, model_step, decision_node_id, position, call_id, tool_name,
                       arguments, visible_text, binding_id, tool_ref, target_ref,
                       model_generation, model_instance_id, configuration_node_id, endpoint_revision
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        claim.turn.turn_id,
                        model_step,
                        decision_node_id,
                        position,
                        call.call_id,
                        call.name,
                        encode_tool_json(call.arguments),
                        call.visible_text,
                        tool.binding_id if tool else None,
                        encode_tool_json([tool.ref.package, tool.ref.version, tool.ref.member])
                        if tool
                        else None,
                        _target_json(accepted_target(claim, tool, call)),
                        delivery.execution_generation,
                        claim.run.instance_id,
                        claim.configuration.source_node_id,
                        endpoint_revision,
                    )
                    for position, call in enumerate(calls)
                    for tool in (bindings.get(call.name),)
                ],
            )

    def batch(self, claim: DeliveryClaim, model_step: int) -> tuple[LogicalToolCall, ...]:
        """读取某次模型响应中已登记的调用和确认结果。"""
        require_claim(self.db, claim)
        return tuple(
            LogicalToolCall(
                row["model_step"],
                row["position"],
                ToolCall(
                    row["call_id"],
                    row["tool_name"],
                    json.loads(row["arguments"]),
                    row["visible_text"],
                ),
                row["binding_id"],
                ToolRef(*json.loads(row["target_ref"])) if row["target_ref"] is not None else None,
                row["state"],
                json.loads(row["result"]) if row["result"] is not None else None,
            )
            for row in self.db.execute(
                """SELECT * FROM managed_tool_calls
                   WHERE turn_id = ? AND model_step = ? ORDER BY position""",
                (claim.turn.turn_id, model_step),
            )
        )

    def start(self, claim: DeliveryClaim, item: LogicalToolCall) -> None:
        """取得逻辑调用的唯一执行机会。"""
        require_claim(self.db, claim)
        if (
            self.db.execute(
                """UPDATE managed_tool_calls SET state = 'running', execution_generation = ?
               WHERE turn_id = ? AND model_step = ? AND position = ?
                 AND call_id = ? AND tool_name = ? AND state = 'pending'""",
                (
                    claim.turn.delivery.execution_generation,
                    claim.turn.turn_id,
                    item.step,
                    item.position,
                    item.call.call_id,
                    item.call.name,
                ),
            ).rowcount
            != 1
        ):
            raise CoreError("STALE_DELIVERY", "工具调用已经失去执行资格")

    def finish(
        self, claim: DeliveryClaim, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> None:
        """确认唯一执行的结果，或由新领取封存已中断的调用。"""
        with write_scope(self.db):
            self._finish(claim, item, value, error)

    def _finish(
        self, claim: DeliveryClaim, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> None:
        require_claim(self.db, claim)
        if (
            self.db.execute(
                """UPDATE managed_tool_calls SET state = 'returned', result = ?, error_code = ?
               WHERE turn_id = ? AND model_step = ? AND position = ?
                 AND call_id = ? AND tool_name = ? AND state = 'running'
                 AND execution_generation <= ?""",
                (
                    encode_tool_json(value),
                    error,
                    claim.turn.turn_id,
                    item.step,
                    item.position,
                    item.call.call_id,
                    item.call.name,
                    claim.turn.delivery.execution_generation,
                ),
            ).rowcount
            != 1
        ):
            raise CoreError("STALE_DELIVERY", "工具调用已经失去结算资格")


def validate_arguments(tool: BoundTool, arguments: dict[str, JsonValue]) -> None:
    """按冻结声明校验模型参数。"""
    try:
        valid = Draft202012Validator(tool.spec.parameters, registry=Registry()).is_valid(arguments)
    except Unresolvable as exc:
        raise CoreError("TOOL_UNAVAILABLE", "工具参数声明包含不可解析的引用") from exc
    if not valid:
        raise CoreError("INVALID_TOOL_ARGUMENTS", "工具参数与声明不符")


def accepted_target(claim: DeliveryClaim, tool: BoundTool | None, call: ToolCall) -> ToolRef | None:
    """从冻结范围确定本次转调或 Skill 读取的真实目标。"""
    policy = claim.tool_policy
    if (
        tool is None
        or tool.ref not in (*CONFIGURATION_ACTIONS, EXECUTE_TOOL, LOAD_SKILL, RUN_SCRIPT)
        or policy is None
    ):
        return None
    try:
        ref = exact_ref(call.arguments.get("ref"))
    except CoreError:
        return None
    if tool.ref in CONFIGURATION_ACTIONS:
        return ref
    script = call.arguments.get("script")
    scope = tuple(item for item in policy.on_demand_targets if item.ref == ref)
    if tool.ref == LOAD_SKILL and any(item.effect == "skill" for item in scope):
        return ref
    if (
        tool.ref == RUN_SCRIPT
        and isinstance(script, str)
        and any(item.effect == "script" and item.script == script for item in scope)
    ):
        return ref
    if (
        tool.ref == EXECUTE_TOOL
        and generic_target(ref)
        and any(item.effect not in ("skill", "script") for item in scope)
    ):
        return ref
    return None


def _target_json(ref: ToolRef | None) -> str | None:
    return encode_tool_json([ref.package, ref.version, ref.member]) if ref is not None else None
