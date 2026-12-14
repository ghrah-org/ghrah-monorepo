"""受管对话的工具选择与持久调用记录。"""

import json
import sqlite3
from dataclasses import dataclass

from ghrah.ability.records import (
    BoundTool,
    JsonValue,
    ToolRef,
    encode_payload_json,
    encode_tool_json,
)
from ghrah.ability.system_entries import (
    CONFIGURATION_ACTIONS,
    EXECUTE_TOOL,
    SCRIPT_RUNNERS,
    SKILL_LOADERS,
    exact_ref,
    generic_target,
)
from ghrah.agents.action_chain import ActionChains
from ghrah.agents.turn_state import ToolCall
from ghrah.communication.managed_messages import effect_receipt
from ghrah.communication.records import DeliveryClaim
from ghrah.communication.turn_control import require_claim, require_head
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
    ends_turn: bool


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
            source = self.db.execute(
                """SELECT original.execution_generation,original.instance_id
                   FROM agent_events e JOIN action_chain_branches b USING (branch_id)
                   JOIN agent_events original ON original.event_id=e.cause_id
                   WHERE e.turn_id=? AND e.node_id=? AND e.kind='model_replied'
                     AND e.node_id=b.head_node_id AND e.execution_generation=?
                     AND original.kind='model_requested' AND original.turn_id=e.turn_id""",
                (claim.turn.turn_id, decision_node_id, delivery.execution_generation),
            ).fetchone()
            if source is None:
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
                        encode_payload_json(call.arguments),
                        call.visible_text,
                        tool.binding_id if tool else None,
                        encode_tool_json([tool.ref.package, tool.ref.version, tool.ref.member])
                        if tool
                        else None,
                        _target_json(accepted_target(claim, tool, call)),
                        source["execution_generation"],
                        source["instance_id"],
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
                bool(row["ends_turn"]),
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
        self,
        claim: DeliveryClaim,
        item: LogicalToolCall,
        value: JsonValue,
        error: str | None,
        *,
        ends_turn: bool = False,
    ) -> None:
        """按原调用和派发代次收存一次结果，不改变分支头。"""
        with write_scope(self.db):
            row = self._row(claim, item)
            if row["execution_generation"] != claim.turn.delivery.execution_generation:
                raise CoreError("STALE_DELIVERY", "不能代替旧领取提交回执")
            self._finish(claim, item, row, value, error, ends_turn=ends_turn)

    def interrupt(self, claim: DeliveryClaim, item: LogicalToolCall) -> JsonValue:
        """新领取复用已提交的消息效果，其他未确认的调用一律封存为未知。"""
        with write_scope(self.db):
            row = self._row(claim, item)
            committed = effect_receipt(self.db, claim.turn.turn_id, item.step, item.position)
            if committed is not None:
                self._finish(claim, item, row, committed, None)
                return committed
            value = {"error": "TOOL_INTERRUPTED", "effect": "unknown"}
            self._finish(claim, item, row, value, "TOOL_INTERRUPTED")
            return value

    def _row(self, claim: DeliveryClaim, item: LogicalToolCall) -> sqlite3.Row:
        require_claim(self.db, claim)
        row = self.db.execute(
            """SELECT * FROM managed_tool_calls WHERE turn_id=? AND model_step=? AND position=?
            AND call_id=? AND tool_name=? AND binding_id IS ?""",
            (
                claim.turn.turn_id,
                item.step,
                item.position,
                item.call.call_id,
                item.call.name,
                item.binding_id,
            ),
        ).fetchone()
        if not row or row["state"] == "pending":
            raise CoreError("STALE_DELIVERY", "调用未派发或身份不符")
        return row

    def _finish(
        self,
        claim: DeliveryClaim,
        item: LogicalToolCall,
        row: sqlite3.Row,
        value: JsonValue,
        error: str | None,
        *,
        ends_turn: bool = False,
    ) -> None:
        encoded = encode_payload_json(value)
        if row["state"] == "returned":
            if (row["result"], row["error_code"], row["ends_turn"]) != (encoded, error, ends_turn):
                raise CoreError("IDEMPOTENCY_CONFLICT", "同一次工具调用返回了不同内容")
            return
        effect = value.get("effect") if isinstance(value, dict) else None
        if effect not in ("none", "unknown", "reported"):
            effect = "unspecified"
        self.db.execute(
            """UPDATE managed_tool_calls SET state='returned',result=?,error_code=?,
                effect_state=?,ends_turn=?
            WHERE turn_id=? AND model_step=? AND position=? AND state='running'""",
            (encoded, error, effect, ends_turn, claim.turn.turn_id, item.step, item.position),
        )

    def adopt(
        self, chains: ActionChains, claim: DeliveryClaim, item: LogicalToolCall, head: str
    ) -> str:
        """只把账本已经收到的结果写入当前分支，同一调用最多产生一个节点。"""
        with write_scope(self.db):
            row = self._row(claim, item)
            require_head(self.db, claim.turn.delivery.branch_id, head)
            if row["state"] != "returned" or require_claim(self.db, claim).delivery.pause_mode:
                raise CoreError("STALE_RECEIPT", "当前不能采用工具回执")
            if self.db.execute(
                """SELECT 1 FROM agent_events WHERE turn_id=?
                   AND kind='tool_returned' AND call_id=?""",
                (claim.turn.turn_id, item.call.call_id),
            ).fetchone():
                return head
            return chains.step(
                claim,
                "tool_returned",
                expected_head=head,
                call_id=item.call.call_id,
                tool_name=item.call.name,
                error_code=row["error_code"],
            )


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
        or tool.ref not in (*CONFIGURATION_ACTIONS, EXECUTE_TOOL, *SKILL_LOADERS, *SCRIPT_RUNNERS)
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
    if tool.ref in SKILL_LOADERS and any(item.effect == "skill" for item in scope):
        return ref
    if (
        tool.ref in SCRIPT_RUNNERS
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
