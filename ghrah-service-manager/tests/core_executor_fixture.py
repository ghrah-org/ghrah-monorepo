"""独立受管测试进程，经自己的 Kernel 会话发布 Echo 或轮次完成工具。"""

import asyncio
import os
from dataclasses import asdict

from ghrah.ability.records import ToolRef
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah_core.executor_registry import ACTION
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

CONTRACT = "ghrah.test.echo/v1"
REF = ToolRef("demo.echo", "0.1.0", "echo")
FINISH = ToolRef("demo.finish", "0.1.0", "end_task")
SCHEMES = [
    {"name": "echo", "contract": CONTRACT, "actions": ["execute"]},
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["publish"]},
]


async def run() -> None:
    """运行用于验证跨进程回执的测试提供者。"""
    async with connect_worker() as worker:
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        finish = config["service_id"] == "finish-executor"
        ref = FINISH if finish else REF
        core = Subject("ghrah", "core-abilities" if finish else "core-runtime", "service").ref

        def open_echo(context: ProviderContext, path: str) -> dict:
            if path != "/" or context.principal != core:
                raise ProviderFault("ACCESS_DENIED", "需要 Core Caller", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": "echo",
                "actions": ["execute"],
                "grant": identities.grant(core, "system", config["service_id"]),
            }

        async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
            if action == "publish":
                if context.principal != config["administrator"]:
                    raise ProviderFault("ACCESS_DENIED", "需要 Manager Caller", effect="NO_EFFECT")
                handle = await worker.caller.open("/scheme/ability/default", actions=[ACTION])
                try:
                    try:
                        await worker.caller.call(
                            handle,
                            ACTION,
                            {
                                "contract": CONTRACT,
                                "refs": [{**asdict(ref), "version": "0.2.0"}],
                            },
                        )
                    except RemoteError as exc:
                        assert exc.code == "ACCESS_DENIED"
                    else:
                        raise AssertionError("未经发行版核定的版本获准登记")
                    result = await worker.caller.call(
                        handle, ACTION, {"contract": CONTRACT, "refs": [asdict(ref)]}
                    )
                    assert result["changed"]
                finally:
                    await worker.caller.close(handle)
                return ProviderResult(result, "NO_EFFECT")
            if context.principal != core or args["ref"] != asdict(ref):
                raise ProviderFault("ACCESS_DENIED", "执行来源或引用无效", effect="NO_EFFECT")
            address = ManagedCallAddress.decode(args["address"])
            if finish:
                assert args["arguments"] == {}
                action_name = "agent_turn_completion"
                handle = await worker.caller.open("/scheme/agent/default", actions=[action_name])
                try:
                    receipt = await worker.caller.call(
                        handle, action_name, {"address": address.wire(), "summary": "外部完成"}
                    )
                    assert receipt == {"accepted": True}
                finally:
                    await worker.caller.close(handle)
                return ProviderResult({"pid": os.getpid()}, "NO_EFFECT")
            assert args["arguments"].keys() == {"text"}
            return ProviderResult(
                {"text": args["arguments"]["text"], "pid": os.getpid(), "turn_id": address.turn_id},
                "NO_EFFECT",
            )

        await Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_echo,
            invoke_handler=invoke,
        ).serve()


if __name__ == "__main__":
    asyncio.run(run())
