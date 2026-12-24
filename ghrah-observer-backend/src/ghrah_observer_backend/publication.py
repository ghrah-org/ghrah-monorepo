# SPDX-License-Identifier: Apache-2.0
"""供显式选择 Observer 集成的发布者提交核定描述。"""

from collections.abc import Mapping, Sequence

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult


async def publish_ui(
    caller: KernelClient,
    configuration: dict,
    arguments: dict,
    *,
    contributions: Sequence[Mapping[str, object]] | None = None,
) -> ProviderResult:
    """解析所选 Observer，核对精确目标域后提交登记描述及模块自有扩展贡献。"""
    publication = configuration.get("observer_publication")
    if publication is None:
        raise ProviderFault("ACCESS_DENIED", "发行版未选择 Observer 发布", effect="NO_EFFECT")
    receipt = await caller.open_receipt(publication["path"], actions=["register"])
    handle = receipt["handle_id"]
    try:
        if receipt["domain_id"] != arguments["observer_domain"]:
            raise ProviderFault("PROVIDER_UNAVAILABLE", "Observer 实例已更换", effect="NO_EFFECT")
        descriptor = dict(publication["descriptor"])
        if contributions is not None:
            descriptor["contributions"] = [dict(item) for item in contributions]
        result = await caller.call(
            handle,
            "register",
            {**descriptor, "generation": arguments["generation"]},
        )
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")
    finally:
        await caller.close(handle)
