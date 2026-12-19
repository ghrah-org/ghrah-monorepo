# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""内置命名服务的受管进程入口。"""

import asyncio

from ..provider import Provider
from ..worker import connect_worker
from .contracts import NAMESPACE_SCHEMES, require_namespace_provider
from .identity import StaticIdentityConfig
from .namespace_provider import NamespaceProvider


async def run_service() -> None:
    """使用启动时核定的身份目录和管理员提供命名服务。"""
    async with connect_worker(requires_ns_root=False) as worker:
        configuration = worker.configuration
        require_namespace_provider(configuration)
        identities = StaticIdentityConfig.from_dict(configuration["identities"])
        service = NamespaceProvider(identities, configuration["administrator"])
        await Provider(
            worker.endpoint,
            worker.enrollment,
            NAMESPACE_SCHEMES,
            open_handler=service.open,
            invoke_handler=service.invoke,
        ).serve()


def main() -> int:
    """读取 Kernel 预建连接和固定服务配置，不接受任意模块加载。"""
    asyncio.run(run_service())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
