"""在每次模型请求前动态生成当前轮可加载的 Skill 目录。"""

import json
from dataclasses import asdict
from html import escape

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, ToolSpec
from ghrah.ability.system_entries import LOAD_SKILL
from ghrah.agents.turn_contracts import TurnToolPolicy
from ghrah.chat.actor import Message

_DESCRIPTION_LIMIT = 500


def _summary(spec: ToolSpec | None) -> str:
    text = " ".join(spec.description.split()) if spec is not None else ""
    if len(text) > _DESCRIPTION_LIMIT:
        text = text[: _DESCRIPTION_LIMIT - 1] + "…"
    return escape(text or "暂无摘要")


def skill_catalog_message(
    abilities: AbilityAccess,
    agent_id: str,
    policy: TurnToolPolicy | None,
    tools: tuple[BoundTool, ...],
) -> Message | None:
    """按实时授权与本轮冻结范围构造成对的 Skill 目录消息，没有可加载项时返回 None。"""
    if policy is None or not any(tool.ref == LOAD_SKILL for tool in tools):
        return None
    targets = {target.ref for target in policy.on_demand_targets if target.effect == "skill"}
    entries = [
        (ref, abilities.catalog.tool_spec(ref))
        for ref in abilities.granted_members(agent_id)
        if ref in targets and abilities.skill_available(ref)
    ]
    if not entries:
        return None
    lines = [
        "<system-reminder>",
        "<available_skills>",
        "以下目录仅列出本 Agent 当前已授权且本轮可加载的 Skill 定位与摘要，正文尚未加载。",
        "需要遵循某个 Skill 时，先调用 `load_skill`，把该条目的 `ref` 原样作为参数 `ref` 传入，"
        "再按返回的正文执行；不要猜测未读取的 Skill 内容，也不要替换版本或成员名。",
    ]
    for ref, spec in entries:
        encoded = json.dumps(asdict(ref), ensure_ascii=False, separators=(",", ":"))
        lines.append(f"- `{escape(ref.package)}/{escape(ref.version)}/{escape(ref.member)}`")
        lines.append(f"  ref: `{encoded}`")
        lines.append(f"  摘要：{_summary(spec)}")
    lines.extend(("</available_skills>", "</system-reminder>"))
    return Message("user", "\n".join(lines))
