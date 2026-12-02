"""渐进式工具发现指引。"""

from .spec import (
    AssemblyContext,
    InjectionChannel,
    InjectionEvent,
    InjectionPayload,
    InjectionSpec,
)


async def provide_tool_guide(ctx: AssemblyContext) -> InjectionPayload | None:
    """开启渐进式工具发现时返回原有指引。"""
    if not ctx.progressive:
        return None
    from ghrah.ability.surface.runtime import DISCLOSURE_GUIDANCE

    return InjectionPayload(DISCLOSURE_GUIDANCE)


TOOL_GUIDE = InjectionSpec(
    name="tool-surface-guide",
    order=100,
    provider=provide_tool_guide,
    channel=InjectionChannel.ONESHOT,
    trigger_on=(InjectionEvent.TOOL_SURFACE_CHANGED,),
)
