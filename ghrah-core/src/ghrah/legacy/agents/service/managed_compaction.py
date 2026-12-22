"""按完整问答压缩受管轮次历史，保留调用和结果的相对顺序。"""

import json
import sqlite3
from typing import TYPE_CHECKING

from ghrah.legacy.agents.entity.managed_compaction import HistoryPrefix
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ModelInput
from ghrah.legacy.agents.service.compaction_input import (
    BATCH_SIZE,
    KEEP_RECENT,
    summary_prompt,
    summary_text,
)
from ghrah.legacy.agents.service.model_tool_wire import input_wire
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.chat.actor import Message, ModelError
from ghrah.legacy.communication.records import DeliveryClaim

if TYPE_CHECKING:
    from ghrah.legacy.agents.service.ports import ToolModel


async def compress_managed_history(
    claim: DeliveryClaim,
    prefix: HistoryPrefix,
    inputs: list[ModelInput],
    model: ToolModel,
    usage: ModelUsage,
) -> tuple[tuple[ModelInput, ...], HistoryPrefix, tuple[int, int, str]] | None:
    """生成一份候选输入，系统提示和活跃的调用与结果保持原样。"""
    portion = summarizable(prefix, inputs)
    if not portion:
        return None
    turns = []
    selected = 0
    prompt: tuple[Message, ...] = ()
    for end, prompt_text, reply in portion:
        turns.append({"input": prompt_text, "reply": reply})
        candidate = summary_prompt(model, turns)
        if candidate is None:
            break
        prompt, selected = candidate, end
    if not prompt:
        return None
    answer = await model.step(prompt, ())
    if isinstance(answer, MeteredReply):
        usage.record_compaction(claim.turn, answer, branch_id=claim.turn.delivery.branch_id)
        if answer.error is not None:
            raise ModelError(answer.error)
        answer = answer.text
    summary = "此前对话摘要：\n" + summary_text(answer)
    candidate = (
        *inputs[: prefix.start],
        Message("user", summary),
        *inputs[selected:],
    )
    return (
        candidate,
        HistoryPrefix(prefix.start + 1, prefix.end - (len(inputs) - len(candidate))),
        (prefix.start, selected, summary),
    )


def record_selection(
    db: sqlite3.Connection,
    turn_id: str,
    call_id: str,
    replacements: tuple[tuple[int, int, str], ...],
) -> None:
    """把有序的临时替换区间和实际摘要关联到请求。每个区间基于上一步的输入。"""
    if replacements:
        db.execute(
            """INSERT INTO model_history_selections VALUES (
                (SELECT event_id FROM agent_events WHERE turn_id=? AND call_id=?
                 AND kind='model_requested'),?
            )""",
            (turn_id, call_id, json.dumps(replacements, ensure_ascii=False)),
        )


def summarizable(prefix: HistoryPrefix, inputs: list[ModelInput]) -> list[tuple[int, str, str]]:
    """按完整问答分组，保留最近四轮，补充和触发消息一起进入摘要。"""
    groups = []
    prompts = []
    for index in range(prefix.start, prefix.end):
        item = inputs[index]
        if not isinstance(item, Message):
            if not prompts:
                break
            prompts.append(json.dumps(input_wire(item), ensure_ascii=False))
            continue
        if any(b.type != "text" for b in item.blocks):
            break
        if item.role == "user":
            prompts.append(item.text)
        elif item.role == "assistant" and prompts:
            groups.append((index + 1, "\n".join(prompts), item.text))
            prompts.clear()
            if len(groups) == BATCH_SIZE + KEEP_RECENT:
                break
        else:
            break
    return groups[:-KEEP_RECENT]
