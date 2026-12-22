"""读取当前受管轮次有权访问的历史正文片段。"""

from ghrah.legacy.ability.records import JsonValue, ToolHandler
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError


def handler(core: Core) -> ToolHandler:
    """构造按当前领取核权的正文读取操作。"""

    async def read_payload(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        address = core.active_managed_call(run)
        if address is None:
            raise CoreError("ACCESS_DENIED", "读取正文需要当前受管工具的领取")
        return core.history.payload_page(address, **arguments)

    return read_payload
