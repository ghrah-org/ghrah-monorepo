"""从当前用户轮次读取编号和处理状态，作为请求快照发送。"""

import json

from .spec import AssemblyContext, InjectionPayload, InjectionSpec

_MAX_APPROVAL_ITEMS = 8
_MAX_IDENTIFIER_LENGTH = 160

_PHASE_DESCRIPTIONS = {
    "new_user_turn": "A new user turn has started. It has no tool results yet.",
    "tool_result_available": (
        "At least one tool call in this user turn has returned a result. "
        "A result can report success, failure, or a blocked action."
    ),
    "waiting_for_approval": ("The tool calls below are still waiting for human approval."),
}


def _render_identifier(value: str) -> str:
    if len(value) > _MAX_IDENTIFIER_LENGTH:
        value = value[:_MAX_IDENTIFIER_LENGTH] + "..."
    return json.dumps(value, ensure_ascii=True).replace("<", r"\u003c").replace(">", r"\u003e")


async def provide_turn_progress(ctx: AssemblyContext) -> InjectionPayload | None:
    """当前分支有用户轮次时，给出编号及本次请求可见的阶段。"""
    if ctx.read_user_turn_progress is None:
        return None
    progress = ctx.read_user_turn_progress()
    if not progress.number:
        return None
    lines = [f"Current user turn number in this session: {progress.number}."]
    if progress.phase is not None:
        lines.append(_PHASE_DESCRIPTIONS[progress.phase])
    pending = progress.pending_approvals
    for item in pending[:_MAX_APPROVAL_ITEMS]:
        ability = _render_identifier(item.ability_name)
        call_id = _render_identifier(item.tool_call_id)
        lines.append(f"- Tool {ability}, tool call ID {call_id}.")
    if len(pending) > _MAX_APPROVAL_ITEMS:
        lines.append(f"- {len(pending) - _MAX_APPROVAL_ITEMS} more tool calls awaiting approval.")
    return InjectionPayload("\n".join(lines))


TURN_NUMBER = InjectionSpec(name="turn-number", order=200, provider=provide_turn_progress)
