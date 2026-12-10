# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""真实受管入口；业务请求不能选择这里运行的服务实现。"""

import asyncio

from ..provider import Provider
from ..worker import connect_worker
from .contracts import NAMESPACE_SCHEMES
from .identity import StaticIdentityConfig
from .namespace_provider import NamespaceProvider


async def run_service() -> None:
    """显式装配服务，正常退出时先关闭宿主资源再关闭两侧端点。"""
    async with connect_worker(requires_ns_root=False) as worker:
        configuration = worker.configuration
        agent = None
        try:
            identities = StaticIdentityConfig.from_dict(configuration["identities"])
            if configuration["provider"] == "namespace":
                service = NamespaceProvider(identities, configuration["administrator"])
                schemes = NAMESPACE_SCHEMES
            elif configuration["provider"] == "agent":
                from .agent_provider import AGENT_SCHEMES, AgentProvider, create_resources

                run_id = worker.caller.session["domain_id"]
                agent = AgentProvider(
                    configuration, await create_resources(configuration, run_id), run_id
                )
                service, schemes = agent, AGENT_SCHEMES
            else:
                raise ValueError("没有声明该受管服务实现")
            await Provider(
                worker.endpoint,
                worker.enrollment,
                schemes,
                open_handler=service.open,
                invoke_handler=service.invoke,
            ).serve()
        finally:
            if agent is not None:
                await agent.aclose()


def main() -> int:
    """读取 Kernel 预建连接和固定服务配置，不接受任意模块加载。"""
    asyncio.run(run_service())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
