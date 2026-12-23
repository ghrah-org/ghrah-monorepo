# SPDX-License-Identifier: Apache-2.0
"""供显式选择 Observer 集成的发布者提交核定描述。"""

import logging

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult


async def publish_ui(caller: KernelClient, configuration: dict, arguments: dict) -> ProviderResult:
    """解析所选 Observer，核对精确目标域后提交原登记描述。"""
    publication = configuration.get("observer_publication")
    if publication is None:
        raise ProviderFault("ACCESS_DENIED", "发行版未选择 Observer 发布", effect="NO_EFFECT")
    receipt = await caller.open_receipt(publication["path"], actions=["register"])
    handle = receipt["handle_id"]
    try:
        if receipt["domain_id"] != arguments["observer_domain"]:
            raise ProviderFault("PROVIDER_UNAVAILABLE", "Observer 实例已更换", effect="NO_EFFECT")
        result = await caller.call(
            handle,
            "register",
            {**publication["descriptor"], "generation": arguments["generation"]},
        )
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")
    finally:
        try:
            await caller.close(handle)
        except (RemoteError, OSError) as exc:
            logging.getLogger(__name__).warning("关闭登记入口失败 reason=%s", type(exc).__name__)
