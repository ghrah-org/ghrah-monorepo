"""通过 Kernel 读取创建 Agent 所需的 Core Ability 成员。"""

from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

ACTION = "ability_choices"
RESOURCE = "/ability-choices"


async def read_choices(
    caller: KernelClient, target: str, context: ProviderContext, arguments: dict
) -> ProviderResult:
    """读取模板可见的能力及其启用条件，保留 Core 分页游标。"""
    if not isinstance(arguments, dict) or not arguments.keys() <= {"cursor"}:
        raise ProviderFault("INVALID_ARGUMENT", "能力候选查询参数无效", effect="NO_EFFECT")
    try:
        handle = await caller.open(target, actions=["catalog_list"])
        try:
            invocation = await caller.invoke(
                handle, "catalog_list", arguments, deadline=context.deadline
            )
            try:
                result = await caller.wait(invocation)
            finally:
                await caller.close(invocation)
        finally:
            await caller.close(handle)
    except (RemoteError, OSError) as exc:
        raise ProviderFault(
            "PROVIDER_UNAVAILABLE", "Core 能力目录暂不可用", effect="NO_EFFECT"
        ) from exc
    if result.error is not None and result.error.code == "INVALID_ARGUMENT":
        raise ProviderFault("INVALID_ARGUMENT", result.error.message, effect="NO_EFFECT")
    if result.error is not None or result.delivery_status != "DELIVERED":
        raise ProviderFault("PROVIDER_UNAVAILABLE", "Core 能力目录暂不可用", effect="NO_EFFECT")
    data = result.value
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("items"), list)
        or "next_cursor" not in data
    ):
        raise ProviderFault("PROVIDER_UNAVAILABLE", "Core 能力目录回应格式无效", effect="NO_EFFECT")
    choices = []
    for entry in data["items"]:
        if not (
            isinstance(entry, dict)
            and all(
                isinstance(entry.get(key), str)
                for key in ("package", "version", "member", "description")
            )
            and type(entry.get("executable")) is bool
            and entry.get("kind") in ("operation", "mcp", "skill")
            and entry.get("requirement")
            in (None, "filesystem_scope", "filesystem_write_approval", "conversation_model")
            and (entry.get("requirement") is None or entry["kind"] == "operation")
        ):
            raise ProviderFault("PROVIDER_UNAVAILABLE", "Core 能力成员格式无效", effect="NO_EFFECT")
        if entry["executable"] or entry["kind"] == "skill" or entry.get("requirement") is not None:
            choices.append(entry)
    return ProviderResult({"items": choices, "next_cursor": data["next_cursor"]}, "NO_EFFECT")
