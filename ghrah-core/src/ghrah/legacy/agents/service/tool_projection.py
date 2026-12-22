"""投影工具调用和结果，保留调用顺序、原身份和完整执行事实。"""

import json
import sqlite3
from dataclasses import replace

from ghrah.legacy.ability.records import MAX_TOOL_BYTES, JsonValue
from ghrah.legacy.agents.entity.turn_state import (
    ExecutionCheckpoint,
    ModelInput,
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.agent_state import Context, ContextEntry
from ghrah.legacy.agents.service.ask import ASK
from ghrah.legacy.agents.service.model_tool_wire import input_wire
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.persistence.payload_files import PayloadFiles


def model_pair(
    db: sqlite3.Connection, claim: DeliveryClaim, call: ToolCall, value: JsonValue
) -> tuple[ToolCall, ToolResult]:
    """向下一步模型暴露有界预览。工具执行和恢复始终读取原始账本。"""
    limit = (claim.tool_policy.payload_fold_bytes if claim.tool_policy else None) or MAX_TOOL_BYTES
    files = PayloadFiles(db, claim.run.agent_id, claim.turn.delivery.branch_id)
    policy = claim.tool_policy
    ask = policy and any(tool.name == call.name and tool.ref == ASK for tool in policy.managed)
    return _pair(files, limit, call, value, ask=bool(ask))


def _pair(
    files: PayloadFiles, limit: int, call: ToolCall, value: JsonValue, *, ask: bool
) -> tuple[ToolCall, ToolResult]:
    arguments = files.project(call.arguments, limit)
    # 人工答复已在提交时转为引用，避免把引用本身再次折叠。
    if not ask:
        value = files.project(value, limit, result=True)
    return replace(call, arguments=arguments), ToolResult(call.call_id, value)


class HistoryTools:
    """仅投影基点可见的调用。沿用原迭代折叠额度，在目标分支提供正文引用。"""

    def __init__(self, db: sqlite3.Connection, agent: str, branch: str, context: Context) -> None:
        self._files = PayloadFiles(db, agent, branch)
        nodes = [e.node_id for e in context.entries if e.declarations]
        self._settings = (
            {
                (node, call): (limit or MAX_TOOL_BYTES, ends)
                for node, call, limit, ends in db.execute(
                    """SELECT c.decision_node_id, c.call_id, s.policy ->> '$.payload_fold_bytes',
                          c.ends_turn
                   FROM json_each(?) ids JOIN managed_tool_calls c ON c.decision_node_id=ids.value
                   LEFT JOIN turn_tool_snapshots s ON s.turn_id=c.turn_id
                        AND s.iteration=c.model_step-1""",
                    (json.dumps(nodes),),
                )
            }
            if nodes
            else {}
        )

    def completion(self, last: ContextEntry) -> str | None:
        """结束工具的回复可能已由结果节点直接承载。"""
        if last.result is not None and self._settings[(last.decision_node_id, last.call_id)][1]:
            value = json.loads(last.result)
            if isinstance(value, dict) and isinstance(value.get("response"), str):
                return value["response"]
        return None

    def turn(self, group: tuple[ContextEntry, ...]) -> list[ModelInput] | None:
        """仅发送完整批次，按声明身份配对，保留补充消息的实际采用位置。"""
        inputs: list[ModelInput] = []
        index = 0
        while index < len(group):
            decision = group[index]
            index += 1
            if not decision.declarations:
                if decision.message is None:
                    return None
                inputs.append(decision.message)
                continue
            calls, results = [], []
            for item in decision.declarations:
                if index == len(group):
                    return None
                entry = group[index]
                index += 1
                key = decision.node_id, item.call_id
                if (entry.decision_node_id, entry.call_id) != key or entry.result is None:
                    return None
                call = ToolCall(
                    item.call_id, item.tool_name, json.loads(item.arguments), item.visible_text
                )
                ref = json.loads(item.tool_ref) if item.tool_ref else None
                call, result = _pair(
                    self._files,
                    self._settings[key][0],
                    call,
                    json.loads(entry.result),
                    ask=ref == [ASK.package, ASK.version, ASK.member],
                )
                calls.append(call)
                results.append(result)
                if self._settings[key][1]:
                    # 结束工具之后同批剩余声明没有执行，不为它们合成结果。
                    break
            inputs.extend(calls)
            inputs.extend(results)
        return inputs


def text_history(inputs: list[ModelInput]) -> list[Message]:
    """供纯文本端点和正式摘要使用，历史工具组作为资料，不发起调用。"""
    history: list[Message] = []
    batch = []
    for item in inputs:
        if not isinstance(item, Message):
            batch.append(input_wire(item))
            continue
        if batch:
            text = "历史工具记录\n" + json.dumps(batch, ensure_ascii=False)
            batch.clear()
            if item.role == "assistant":
                item = replace(item, text=text + "\n" + item.text)
            else:
                history.append(Message("assistant", text))
        history.append(item)
    if batch:
        history.append(
            Message("assistant", "历史工具记录\n" + json.dumps(batch, ensure_ascii=False))
        )
    return history


def prepare_history(state: ExecutionCheckpoint, *, structured: bool) -> None:
    """冻结前只调整历史副本。当前轮次的工具身份和协议始终不改。"""
    if not state.uncompressed_history:
        return
    start, end = state.uncompressed_history
    if not any(isinstance(item, ToolCall) for item in state.inputs[:end]):
        return
    if not structured:
        history = text_history(state.inputs[:end])
        state.inputs[:end] = history
        state.uncompressed_history = (min(start, len(history)), len(history))
        return

    # 端点可能在不同 Turn 重复分配编号。保留最新的一对，只给更早的同名对换名。
    reserved = {i.call_id for i in state.inputs if isinstance(i, ToolCall)}
    seen = {i.call_id for i in state.active_inputs if isinstance(i, ToolCall)}
    aliases = {}
    counter = 0
    for index in reversed(range(end)):
        item = state.inputs[index]
        if isinstance(item, ToolResult):
            if item.call_id in seen:
                while (alias := f"history_{counter}") in reserved:
                    counter += 1
                reserved.add(alias)
                aliases[item.call_id] = alias
                state.inputs[index] = replace(item, call_id=alias)
            seen.add(item.call_id)
        elif isinstance(item, ToolCall) and item.call_id in aliases:
            state.inputs[index] = replace(item, call_id=aliases.pop(item.call_id))
