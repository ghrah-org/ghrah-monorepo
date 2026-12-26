# SPDX-License-Identifier: Apache-2.0
"""供显式选择 Observer 集成的发布者提交核定描述。"""

import logging

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

REGISTRY_CONTRACT = "ghrah.observer.registry/v1"


async def publish_ui(caller: KernelClient, configuration: dict, arguments: dict) -> ProviderResult:
    """仅向核定域提交受管登记。重复登记无副作用，回执不明时禁止推断可安全重试。"""
    publication = configuration.get("observer_publication")
    if publication is None:
        raise ProviderFault("ACCESS_DENIED", "发行版未选择 Observer 发布", effect="NO_EFFECT")
    if (
        not isinstance(publication, dict)
        or not isinstance(publication.get("path"), str)
        or not publication["path"].startswith("/")
        or not isinstance(publication.get("descriptor"), dict)
        or not isinstance(arguments, dict)
        or not isinstance(arguments.get("observer_domain"), str)
        or not arguments["observer_domain"].strip()
        or type(arguments.get("generation")) is not int
        or arguments["generation"] <= 0
    ):
        raise ProviderFault("INVALID_ARGUMENT", "Observer 发布参数无效", effect="NO_EFFECT")
    receipt = await caller.open_receipt(publication["path"], actions=["register"])
    handle = receipt["handle_id"]
    try:
        if receipt.get("domain_id") != arguments["observer_domain"]:
            raise ProviderFault("PROVIDER_UNAVAILABLE", "Observer 实例已更换", effect="NO_EFFECT")
        result = await caller.call(
            handle,
            "register",
            {**publication["descriptor"], "generation": arguments["generation"]},
        )
        if (
            not isinstance(result, dict)
            or result.get("registered") is not True
            or type(result.get("changed")) is not bool
        ):
            raise ProviderFault("PROTOCOL_ERROR", "Observer 受管登记回执无效", effect="UNKNOWN")
        return ProviderResult(result, "EFFECT_OCCURRED" if result["changed"] else "NO_EFFECT")
    finally:
        try:
            await caller.close(handle)
        except (RemoteError, OSError) as exc:
            logging.getLogger(__name__).warning("关闭登记入口失败 reason=%s", type(exc).__name__)
