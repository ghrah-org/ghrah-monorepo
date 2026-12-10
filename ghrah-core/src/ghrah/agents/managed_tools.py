"""受管对话的工具选择与持久调用记录。"""

import json
import sqlite3
from dataclasses import asdict, dataclass

from ghrah.ability.access import AbilityAccess
from ghrah.ability.binding_policy import name_conflict
from ghrah.ability.records import (
    BoundTool,
    JsonValue,
    ToolRef,
    encode_tool_json,
    valid_model_tool_name,
)
from ghrah.agents.branch_configuration import BranchBinding, BranchConfiguration, BranchToolChoice
from ghrah.agents.turn_state import ToolCall
from ghrah.communication.records import DeliveryClaim
from ghrah.communication.turn_control import require_claim
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from jsonschema import Draft202012Validator


@dataclass(frozen=True, slots=True)
class BranchTool:
    """描述分支中的一个工具名及 Core 的声明决定。"""

    binding: BranchBinding
    tool: BoundTool | None
    reason: str | None

    def wire(self, abilities: AbilityAccess) -> dict:
        """导出生效状态和独立的执行入口装配状态。"""
        return {
            **self.binding.model_dump(mode="json"),
            "declared": self.tool is not None,
            "reason": self.reason,
            "executor_registered": abilities.trusted_managed(self.binding.ref),
        }


def branch_tools(
    abilities: AbilityAccess, agent_id: str, config: BranchConfiguration
) -> tuple[BranchTool, ...]:
    """按分支快照和实时授权解析工具，供管理读面与模型共用。"""
    current = {tool.name: tool for tool in abilities.authorized_tools(agent_id)}
    selected = set(config.abilities)
    rows = []
    for binding in config.bindings:
        bound = current.pop(binding.name, None)
        reason = None
        if binding.ref not in selected:
            reason = "ABILITY_NOT_SELECTED"
        elif bound is None:
            reason = "BINDING_UNAVAILABLE"
        elif bound.ref != binding.ref:
            reason = "BINDING_MISMATCH"
        elif not abilities.managed_declarable(binding.ref):
            reason = "TOOL_NOT_MANAGED"
        elif not valid_model_tool_name(binding.name):
            reason = "INVALID_TOOL_NAME"
        rows.append(BranchTool(binding, bound if reason is None else None, reason))
    rows.extend(
        BranchTool(BranchBinding(name=tool.name, ref=tool.ref), None, "TOOL_NOT_SELECTED")
        for tool in current.values()
    )
    return tuple(sorted(rows, key=lambda row: row.binding.name))


def _selectable_aliases(abilities: AbilityAccess, agent_id: str) -> dict[ToolRef, list[str]]:
    aliases: dict[ToolRef, list[str]] = {
        ref: [] for ref in abilities.granted_members(agent_id) if abilities.managed_declarable(ref)
    }
    for tool in abilities.authorized_tools(agent_id):
        if tool.ref in aliases and valid_model_tool_name(tool.name):
            aliases[tool.ref].append(tool.name)
    return aliases


def tool_candidates(abilities: AbilityAccess, agent_id: str) -> list[dict]:
    """列出获授权且可声明的成员，包含尚未绑定和离线的工具。"""
    return [
        {
            "ref": asdict(ref),
            "aliases": aliases,
            "executor_registered": abilities.trusted_managed(ref),
        }
        for ref, aliases in _selectable_aliases(abilities, agent_id).items()
    ]


def select_branch_tools(
    abilities: AbilityAccess,
    agent_id: str,
    configuration: BranchConfiguration,
    choices: list[BranchToolChoice],
) -> tuple[BranchConfiguration, bool]:
    """在分支写事务内补齐绑定并更新本分支的可选工具集合。"""
    aliases = _selectable_aliases(abilities, agent_id)
    retained = {
        binding.name: binding for binding in configuration.bindings if binding.ref not in aliases
    }
    preferred: dict[ToolRef, str] = {}
    for item in configuration.bindings:
        if item.name in aliases.get(item.ref, ()):
            preferred.setdefault(item.ref, item.name)

    selected: dict[str, BranchBinding] = {}
    changed = False
    for choice in choices:
        ref = choice.ref
        if not abilities.explain(agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "Agent 尚未获授该能力成员")
        if ref not in aliases:
            raise CoreError("INVALID_TOOL_SELECTION", "该能力成员不能声明为受管工具")
        names = aliases[ref]
        default = ref.member if not names or ref.member in names else names[0]
        name = choice.name if choice.name is not None else preferred.get(ref, default)
        previous = retained.get(name) or selected.get(name)
        if previous is not None:
            if previous.ref != ref:
                raise name_conflict(name, ref, previous.ref)
            raise CoreError("INVALID_TOOL_SELECTION", "分支工具名重复")
        bound = abilities.bind_in_transaction(agent_id, name, ref)
        changed |= name not in names
        selected[name] = BranchBinding(name=bound.name, ref=bound.ref)

    refs = dict.fromkeys(ref for ref in configuration.abilities if ref not in aliases)
    refs.update(dict.fromkeys(binding.ref for binding in selected.values()))
    config = configuration.model_copy(
        update={"abilities": tuple(refs), "bindings": (*retained.values(), *selected.values())}
    )
    return config, changed


def managed_tools(abilities: AbilityAccess, claim: DeliveryClaim) -> tuple[BoundTool, ...]:
    """从领取所固定的分支工具中取出模型可以使用的声明。"""
    if not claim.turn.delivery.exclusive:
        return ()
    rows = branch_tools(abilities, claim.run.agent_id, claim.configuration.configuration)
    return tuple(row.tool for row in rows if row.tool is not None)


def validate_tool_selection(
    abilities: AbilityAccess,
    agent_id: str,
    before: BranchConfiguration,
    after: BranchConfiguration,
) -> None:
    """拒绝新增的无效工具选择，允许保留原有历史问题。"""
    if (before.abilities, before.bindings) == (after.abilities, after.bindings):
        return
    previous = {(row.binding, row.reason) for row in branch_tools(abilities, agent_id, before)}
    for row in branch_tools(abilities, agent_id, after):
        if (
            row.reason is not None
            and row.reason not in ("TOOL_NOT_SELECTED", "TOOL_NOT_MANAGED")
            and (row.binding, row.reason) not in previous
        ):
            raise CoreError("INVALID_TOOL_SELECTION", f"工具 {row.binding.name}：{row.reason}")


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
