"""在每次模型请求前注入实例绑定的 Skill 目录摘要。"""

import json
from dataclasses import asdict, replace

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.agents.entity.turn_state import ModelInput
from ghrah.legacy.chat.actor import Message


def with_skill_reminder(
    inputs: tuple[ModelInput, ...], reminder: str | None
) -> tuple[ModelInput, ...]:
    """返回仅本次模型请求可见的输入视图，把纯文本提醒拼入最新用户消息。

    历史用户消息、其他输入和原元组均保持不变；没有提醒时原样返回。若提醒非空
    却找不到用户消息，则拒绝静默跳过注入。
    """
    if not reminder:
        return inputs
    for index in range(len(inputs) - 1, -1, -1):
        item = inputs[index]
        if isinstance(item, Message) and item.role == "user":
            text = f"{item.text}\n\n{reminder}" if item.text else reminder
            return (*inputs[:index], replace(item, text=text), *inputs[index + 1 :])
    raise ValueError("Skill 提醒缺少可注入的用户消息")


def bound_skills_message(abilities: AbilityAccess, agent_id: str) -> str | None:
    """实时读取绑定技能的目录摘要；未绑定或无可用摘要时返回 None。"""
    skills = abilities.bound_skill_catalog(agent_id)
    if not skills:
        return None
    lines = [
        "<system-reminder>",
        "<available_skills>",
        "以下 Skill 已绑定到当前 Agent，仅列出名称、用途与精确引用；正文不会随请求注入。"
        "需要使用某个技能时，调用已提供的 `load_skill` 按需读取，"
        "并按工具参数要求传技能名或精确引用。",
    ]
    for ref, description in skills:
        encoded = json.dumps(asdict(ref), ensure_ascii=False, separators=(",", ":"))
        summary = " ".join(description.split()) or "未提供用途说明"
        lines.append(f"- `{ref.member}`: {summary}")
        lines.append(f"  ref: `{encoded}`")
    lines.extend(("</available_skills>", "</system-reminder>"))
    return "\n".join(lines)
