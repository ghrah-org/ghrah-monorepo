# SPDX-License-Identifier: Apache-2.0
"""在装配时解析可选的 Observer 发布接口。无界面组合不加载任何发布客户端。"""

from collections.abc import Awaitable, Callable
from importlib import import_module
from inspect import iscoroutinefunction, signature

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

type Publisher = Callable[[KernelClient, dict, dict], Awaitable[ProviderResult]]


def resolve_publisher(config: dict) -> Publisher | None:
    """只有发行版选入发布描述时才要求三参数的异步登记接口。"""
    publication = config.get("observer_publication")
    if publication is None:
        return None
    if (
        not isinstance(publication, dict)
        or not isinstance(publication.get("path"), str)
        or not publication["path"].startswith("/")
        or not isinstance(publication.get("descriptor"), dict)
    ):
        raise ValueError("Core 的 Observer 发布描述不完整")
    try:
        # 现有客户端的公开导入路径。独立客户端可继续提供这个模块。
        module = import_module("ghrah_observer_backend.publication")
    except ImportError as exc:
        raise ValueError("选用能力界面须安装 Observer 发布客户端") from exc
    publish = getattr(module, "publish_ui", None)
    if not iscoroutinefunction(publish):
        raise ValueError("Observer 发布客户端缺少异步 publish_ui")
    try:
        signature(publish).bind(None, config, {})
    except (TypeError, ValueError) as exc:
        raise ValueError("Observer 的 publish_ui 调用签名不兼容") from exc
    return publish
