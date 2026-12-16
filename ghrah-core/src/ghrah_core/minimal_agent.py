"""最小发行版的普通调用方，通过公开 Agent 操作引导默认实例。"""

import asyncio
from uuid import uuid4

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

SCHEMES = [{"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]}]


async def ensure_agent(caller: KernelClient) -> ProviderResult:
    """重放同一创建请求，只有 Core 尚未运行该 Agent 时才分配新实例。"""
    handle = await caller.open(
        "/scheme/agent/default", actions=["agent_create", "agent_get", "agent_start"]
    )
    try:
        receipt = await caller.call(
            handle,
            "agent_create",
            {
                "request_id": "core-minimal-default",
                "name": "Agent",
                "abilities": [
                    {
                        "package": "ghrah.core",
                        "version": "0.1.0",
                        "member": "conversation",
                        "kind": "operation",
                    }
                ],
            },
        )
        agent = {"agent_id": receipt["agent_id"]}
        state = await caller.call(handle, "agent_get", agent)
        instance = state["instance_id"]
        if instance is None:
            run = await caller.call(
                handle,
                "agent_start",
                {
                    **agent,
                    "instance_id": uuid4().hex,
                    "expected_revision": state["config_revision"],
                },
            )
            instance = run["instance_id"]
        return ProviderResult(
            {**agent, "branch_id": state["default_branch_id"], "agent_instance_id": instance},
            "EFFECT_OCCURRED" if state["instance_id"] is None else "NO_EFFECT",
        )
    finally:
        await caller.close(handle)


async def run() -> None:
    """只接受服务管理器的就绪检查，不对外发布业务入口。"""
    async with connect_worker(
        accept_shared_mapping=True, rpc_payload_directions=("result",)
    ) as worker:

        def deny(context: ProviderContext, path: str) -> dict:
            raise ProviderFault("ACCESS_DENIED", "引导服务没有公开路径", effect="NO_EFFECT")

        async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
            if context.principal != worker.configuration["administrator"] or action != "ready":
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            return await ensure_agent(worker.caller)

        await Provider(
            worker.endpoint, worker.enrollment, SCHEMES, open_handler=deny, invoke_handler=invoke
        ).serve()


if __name__ == "__main__":
    asyncio.run(run())
