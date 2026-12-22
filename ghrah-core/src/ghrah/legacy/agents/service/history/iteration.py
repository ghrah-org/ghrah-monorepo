"""由固定输入和带位置的回执重建一次逻辑请求，绝不读取实时工具目录。"""

from dataclasses import asdict

from ghrah.legacy.agents.service.model_tool_wire import input_wire
from ghrah.legacy.errors import CoreError

from .ports import IterationReader
from .records import Attempt
from .tools import calls_at


def _attempt(fact: Attempt, clipped: bool) -> dict:
    item = asdict(fact)
    if fact.received is not None and fact.receipt is None:
        raise CoreError("HISTORY_UNAVAILABLE", "模型回执内容缺失")
    if clipped and not fact.node_id:
        item["receipt"] = None
    elif isinstance(item["receipt"], dict):
        item["receipt"].pop("diagnostic", None)
    item["status"] = next(
        (k for k in ("resolved", "received", "interrupted", "dispatched") if item[k] is not None),
        "prepared",
    )
    return item


def iteration_at(
    reader: IterationReader, turn_id: str, iteration: int, cutoff: int, clipped: bool
) -> dict:
    """按从零开始的迭代序号读取当时的模型输入、声明、尝试和调用结果。"""
    if type(iteration) is not int or not 0 <= iteration < 2**63:
        raise CoreError("INVALID_ARGUMENT", "迭代序号无效")
    facts = reader.attempts(turn_id, iteration, cutoff)
    if not facts:
        raise CoreError("ITERATION_NOT_FOUND", "可见范围内没有该迭代")
    attempts = [_attempt(fact, clipped) for fact in facts]
    fixed = reader.inputs(turn_id, iteration)
    if fixed is None or fixed.checkpoint.iterations != iteration:
        raise CoreError("HISTORY_UNAVAILABLE", "原迭代的输入或工具快照缺失或无效")
    checkpoint = fixed.checkpoint
    return {
        "iteration": iteration,
        "request_id": fixed.request_id,
        "base_node_id": fixed.base_node_id,
        "state_node_id": fixed.state_node_id,
        "configuration_node_id": fixed.configuration_node_id,
        "delivery_cutoff": fixed.delivery_cutoff,
        "configuration_cutoff": fixed.configuration_cutoff,
        "delivery_ids": list(fixed.delivery_ids),
        "inputs": [input_wire(item) for item in checkpoint.model_inputs()],
        "replacements": [list(item) for item in checkpoint.replacements],
        "managed": fixed.managed,
        "policy": fixed.policy.model_dump(mode="json"),
        "attempts": attempts,
        "adopted_call_id": next((a.call_id for a in facts if a.node_id), None),
        "tools": calls_at(reader, turn_id, cutoff, step=iteration + 1, clipped=clipped),
    }
