"""在每次模型请求前直接注入实例绑定的 Skill 正文。"""

import json
from dataclasses import asdict
from html import escape

from ghrah_core.legacy.ability.access import AbilityAccess
from ghrah_core.legacy.chat.actor import Message


def bound_skills_message(abilities: AbilityAccess, agent_id: str) -> Message | None:
    """实时读取绑定技能及正文；任何缺失均显式失败，撤销后下一轮立即消失。"""
    skills = abilities.bound_skill_documents(agent_id)
    if not skills:
        return None
    lines = [
        "<system-reminder>",
        "<bound_skills>",
        "以下 Skill 已绑定到当前 Agent，正文随每次模型请求直接生效；"
        "无需调用 `load_skill`，也不要替换版本或成员名。",
    ]
    for ref, content in skills:
        encoded = json.dumps(asdict(ref), ensure_ascii=False, separators=(",", ":"))
        lines.append(
            f'<skill package="{escape(ref.package)}" version="{escape(ref.version)}" '
            f'member="{escape(ref.member)}" ref="{escape(encoded)}">'
        )
        lines.append(content)
        lines.append("</skill>")
    lines.extend(("</bound_skills>", "</system-reminder>"))
    return Message("user", "\n".join(lines))
