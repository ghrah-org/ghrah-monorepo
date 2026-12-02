"""按命名槽位组装会话固定的系统提示词。"""

from collections.abc import Mapping
from enum import IntEnum


class StableSection(IntEnum):
    """固定提示词的分节顺序。"""

    IDENTITY = -1000
    PERSONA_PREFIX = 0
    BEHAVIOR = 200
    TOOL_GUIDE = 1000
    PERSONA_SUFFIX = 10200


def render_stable_prompt(
    *, defaults: Mapping[StableSection, str], scoped: Mapping[StableSection, str]
) -> str:
    """按槽位拼接；当前 Agent 登记的分节覆盖同名的公共分节。"""
    sections = dict(defaults) | dict(scoped)
    return "\n\n".join(sections[slot] for slot in StableSection if sections.get(slot))


def render_agent_prompt(persona: str, behavior: str) -> str:
    """将模板或会话提供的人格与部署行为规范组合。"""
    return render_stable_prompt(
        defaults={StableSection.BEHAVIOR: behavior.strip()},
        scoped={StableSection.PERSONA_PREFIX: persona},
    )
