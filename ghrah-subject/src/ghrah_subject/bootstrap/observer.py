# SPDX-License-Identifier: Apache-2.0
"""仅在启用界面登记时解析发布客户端，兼容既有整包中的后端模块。"""

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult


async def publish_ui(caller: KernelClient, config: dict, arguments: dict) -> ProviderResult:
    """沿用原登记回执，客户端自身的安装错误直接上报。"""
    try:
        from ghrah_observer_client import publish_ui as publish
    except ModuleNotFoundError as exc:
        if exc.name != "ghrah_observer_client":
            raise
        from ghrah_observer_backend.publication import publish_ui as publish

    return await publish(caller, config, arguments)
