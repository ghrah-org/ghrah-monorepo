"""从已采用的状态投影模型历史，派生只共享节点，不复制未完成调用。"""

import json
from itertools import groupby

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import BoundTool
from ghrah.legacy.agents.entity.turn_state import ModelInput
from ghrah.legacy.agents.service.agent_state import Context, ContextEntry
from ghrah.legacy.agents.service.tool_projection import HistoryTools
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.errors import CoreError


def dialogue(context: Context, tools: HistoryTools | None = None) -> tuple[ModelInput, ...]:
    """完整问答沿用对话格式，未配齐的工具只作为有来源的历史资料。"""
    messages: list[ModelInput] = []
    if context.summary:
        messages.append(Message("user", "此前对话摘要：\n" + context.summary.text))
    for _, items in groupby(context.entries, key=lambda item: item.turn_id):
        group = tuple(items)
        first, last = group[0], group[-1]
        if first.kind != "message_adopted" or first.message is None:
            raise CoreError("AGENT_STATE_UNAVAILABLE", "上下文缺少已采用的输入")
        answered = last.kind in ("reply_adopted", "model_replied") and not last.declarations
        completion = tools.completion(last) if tools else None
        if tools and (answered or completion is not None) and any(e.declarations for e in group):
            projected = tools.turn(group)
            if projected is not None:
                messages.extend(projected)
                if completion is not None:
                    messages.append(Message("assistant", completion))
                continue
            messages.append(_fragment(group))
        elif answered:
            assert last.message is not None
            messages.extend(e.message for e in group if e.kind == "message_adopted" and e.message)
            messages.append(last.message)
        elif all(e.kind == "message_adopted" for e in group):
            messages.extend(e.message for e in group if e.message)
        else:
            messages.extend(
                e.message
                for e in group
                if e.kind == "message_adopted" and e.message and e.message.blocks
            )
            messages.append(_fragment(group))
    return tuple(messages)


def _fragment(group: tuple[ContextEntry, ...]) -> Message:
    first = group[0]
    assert first.message is not None
    evidence = (
        [] if first.message.blocks else [{"用户输入": first.message.text, "来源": first.node_id}]
    )
    declarations = {}
    for entry in group[1:]:
        if entry.kind == "message_adopted" and entry.message:
            if not entry.message.blocks:
                evidence.append({"用户补充": entry.message.text, "来源": entry.node_id})
        elif entry.message and entry.message.text:
            evidence.append({"模型已返回": entry.message.text, "来源": entry.node_id})
        for call in entry.declarations:
            declarations[entry.node_id, call.call_id] = call
        if entry.result is not None:
            call = declarations.get((entry.decision_node_id, entry.call_id))
            if call is None:
                raise CoreError("AGENT_STATE_UNAVAILABLE", "工具结果没有可见的原始调用")
            evidence.append(
                {
                    "来源": entry.node_id,
                    "调用": call.call_id,
                    "工具": call.tool_name,
                    "参数": json.loads(call.arguments),
                    "结果": json.loads(entry.result),
                    "错误": entry.error_code,
                }
            )
    return Message(
        "assistant",
        "派生前已记录的对话片段（历史资料）\n" + json.dumps(evidence, ensure_ascii=False),
    )


def check_inherited_tools(
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    tools: tuple[BoundTool, ...],
    *,
    managed: bool,
) -> None:
    """首次从共享节点开始推理时复核原绑定，拒绝撤权或同名换绑。"""
    agent_id, snapshot = claim.run.agent_id, claim.configuration
    if not snapshot.shared:
        return
    config = snapshot.for_admission()
    if config.tool_mode == "override" and config.model_options.tools is not False:
        current = {(t.binding_id, t.name, t.ref) for t in abilities.authorized_tools(agent_id)}
        for binding in config.bindings:
            if (binding.binding_id, binding.name, binding.ref) not in current:
                raise CoreError("ABILITY_DENIED", "派生节点的工具绑定已失效")
    if any(not abilities.binding_current(agent_id, t, managed=managed) for t in tools):
        raise CoreError("ABILITY_DENIED", "派生分支领取后的工具授权或绑定已经变化")
