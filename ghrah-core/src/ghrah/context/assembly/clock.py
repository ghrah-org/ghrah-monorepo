"""开轮时间由 Agent 捕获，由一次性 provider 送进本轮首次请求。"""

from datetime import UTC, datetime

from .spec import AssemblyContext, InjectionChannel, InjectionEvent, InjectionPayload, InjectionSpec


def read_clock() -> str:
    """读取带明确时区的系统时间。"""
    return datetime.now(UTC).isoformat(timespec="seconds")


async def provide_current_time(ctx: AssemblyContext) -> InjectionPayload | None:
    """展示已捕获的用户开轮时间。"""
    if ctx.user_turn_started_at is None:
        return None
    return InjectionPayload(f"User turn started at {ctx.user_turn_started_at} (UTC).")


CURRENT_TIME = InjectionSpec(
    name="current-time",
    order=300,
    provider=provide_current_time,
    channel=InjectionChannel.ONESHOT,
    trigger_on=(InjectionEvent.USER_TURN_START,),
)
