"""当前 Agent 的技能目录快照。"""

from collections.abc import Sequence

from ghrah.ability.loading.skill_context import SkillCatalogEntry, next_skill_reminder

from .spec import (
    AssemblyContext,
    InjectionPayload,
    InjectionSpec,
)

_UNBOUND_SKILLS_TEMPLATE = (
    "<system-reminder>\n"
    "These skills are available but not bound to this session: {names}. "
    "Call bind_member with a catalog name (for example `{example}`) to bind one; "
    "unbound skills are not part of the catalog above.\n"
    "</system-reminder>"
)


def _unbound_skills_note(names: list[str]) -> str:
    """可见但未绑定技能的提示：只给名字和绑定入口，不展开摘要。"""
    return _UNBOUND_SKILLS_TEMPLATE.format(
        names=", ".join(f"`{name}`" for name in names), example=names[0]
    )


class SkillReminder:
    """按会话保留上一版目录摘要，渲染绑定目录及未绑定提示。"""

    def __init__(self) -> None:
        self._skill_digest: str | None = None
        self._request_base_digest: str | None = None

    def begin_request(self) -> None:
        """固定本次请求及其重试用于目录比较的基准。"""
        self._request_base_digest = self._skill_digest

    def render(
        self,
        bound: Sequence[SkillCatalogEntry],
        unbound: Sequence[SkillCatalogEntry],
        *,
        retry: bool = False,
    ) -> str | None:
        if not retry:
            self.begin_request()
        text, digest = next_skill_reminder(bound, self._request_base_digest)
        self._skill_digest = digest
        if not bound and unbound:
            # 有技能但不绑定：不发"没有技能"的空目录文案，只给可发现提示。
            text = None
        if not unbound:
            return text
        note = _unbound_skills_note([item.catalog_name for item in unbound])
        return f"{text}\n\n{note}" if text else note


async def provide_skill_catalog(ctx: AssemblyContext) -> InjectionPayload | None:
    """通过当前 Agent 的读取入口生成本轮提醒，保留目录清空提示。"""
    if ctx.read_skill_reminder is None:
        raise RuntimeError("Missing skill catalog reader")
    text = await ctx.read_skill_reminder()
    return InjectionPayload(text) if text else None


SKILL_CATALOG = InjectionSpec(
    name="skill-catalog",
    order=400,
    provider=provide_skill_catalog,
)
