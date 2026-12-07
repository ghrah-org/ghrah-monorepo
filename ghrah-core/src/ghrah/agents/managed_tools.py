"""受管对话的只读工具选择与持久调用记录。"""

import json
import re
import sqlite3
from dataclasses import dataclass

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue, encode_tool_json
from ghrah.agents.turn_contracts import TurnAdmission
from ghrah.agents.turn_state import ToolCall
from ghrah.communication.records import DeliveryClaim
from ghrah.communication.turn_control import require_claim
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from jsonschema import Draft202012Validator


def managed_tools(abilities: AbilityAccess, claim: DeliveryClaim) -> tuple[BoundTool, ...]:
    """按已冻结的分支选择及实时有效授权声明受信的只读工具。"""
    admission = TurnAdmission.EXCLUSIVE if claim.turn.delivery.exclusive else TurnAdmission.SHARED
    if admission is TurnAdmission.SHARED:
        return ()
    config = claim.configuration.configuration
    selected = {(item.name, item.ref) for item in config.bindings if item.ref in config.abilities}
    return tuple(
        tool
        for tool in abilities.tools(claim.run)
        if abilities.trusted_readonly(tool.ref)
        and (tool.name, tool.ref) in selected
        and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tool.name)
    )


@dataclass(frozen=True, slots=True)
class LogicalToolCall:
    """一次响应内的逻辑工具位置与执行状态。"""

    step: int
    position: int
    call: ToolCall
    binding_id: str | None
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
    ) -> None:
        """原子登记整个模型响应及其声明时的绑定身份。"""
        bindings = {tool.name: tool for tool in tools}
        delivery = claim.turn.delivery
        with transaction(self.db):
            require_claim(self.db, claim)
            self.db.executemany(
                """INSERT INTO managed_tool_calls (
                       turn_id, model_step, position, call_id, tool_name,
                       arguments, visible_text, binding_id, tool_ref,
                       model_generation, model_instance_id, configuration_node_id, endpoint_revision
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        claim.turn.turn_id,
                        model_step,
                        position,
                        call.call_id,
                        call.name,
                        encode_tool_json(call.arguments),
                        call.visible_text,
                        tool.binding_id if tool else None,
                        encode_tool_json([tool.ref.package, tool.ref.version, tool.ref.member])
                        if tool
                        else None,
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
               WHERE turn_id = ? AND model_step = ? AND position = ? AND state = 'pending'""",
                (
                    claim.turn.delivery.execution_generation,
                    claim.turn.turn_id,
                    item.step,
                    item.position,
                ),
            ).rowcount
            != 1
        ):
            raise CoreError("STALE_DELIVERY", "工具调用已经失去执行资格")

    def finish(
        self, claim: DeliveryClaim, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> None:
        """确认唯一执行的结果，或由新领取封存已中断的调用。"""
        require_claim(self.db, claim)
        if (
            self.db.execute(
                """UPDATE managed_tool_calls SET state = 'returned', result = ?, error_code = ?
               WHERE turn_id = ? AND model_step = ? AND position = ? AND state = 'running'
                 AND execution_generation <= ?""",
                (
                    encode_tool_json(value),
                    error,
                    claim.turn.turn_id,
                    item.step,
                    item.position,
                    claim.turn.delivery.execution_generation,
                ),
            ).rowcount
            != 1
        ):
            raise CoreError("STALE_DELIVERY", "工具调用已经失去结算资格")


def managed_tool_error(item: LogicalToolCall, tool: BoundTool | None) -> str | None:
    """执行前校验实时绑定身份和声明中的参数结构。"""
    if tool is None or tool.binding_id != item.binding_id:
        return "ABILITY_DENIED"
    if not Draft202012Validator(tool.spec.parameters).is_valid(item.call.arguments):
        return "INVALID_TOOL_ARGUMENTS"
    return None
