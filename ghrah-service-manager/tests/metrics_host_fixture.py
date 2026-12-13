"""独立服务持有 v2 定义及实现，向已启动的 Core 登记并发布。"""

import asyncio
import os
from dataclasses import asdict

from ghrah.ability.host import HostCall, HostOffer
from ghrah.ability.records import ToolRef
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah_core.executor_registry import ACTION, DECLARE, EXECUTE
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

CONTRACT = "demo.metrics/v1"
REF = ToolRef("lab.metrics", "1.0.0", "measure")
SCHEMES = [
    {"name": "metrics", "contract": CONTRACT, "actions": [EXECUTE]},
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish_executor"],
    },
]


def definition() -> dict:
    """完整定义只由外部进程提供。path 是成员元数据，Core 不读取脚本。"""
    return {
        "format": "ghrah.ability-definition",
        "schema_version": "2",
        "identity": {"namespace": "lab", "name": "metrics", "version": REF.version},
        "title": "文本度量",
        "description": "统计文本长度",
        "members": [
            {
                "namespace": "lab",
                "name": "metrics",
                "member": "lab.metrics.measure",
                "type": "operation",
                "version": REF.version,
                "ability_type": "external",
                "data": {
                    "title": "计数",
                    "description": "返回指定文本的字符数",
                    "path": "lab/metrics/1.0.0/operations/measure.py",
                    "input_schema": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                        "additionalProperties": False,
                    },
                    "output_schema": {
                        "type": "object",
                        "properties": {"length": {"type": "integer"}, "pid": {"type": "integer"}},
                        "required": ["length", "pid"],
                        "additionalProperties": False,
                    },
                    "execution": {
                        "mode": "request",
                        "timeout_ms": 3000,
                        "cancellation": "cooperative",
                        "on_revoke": "drain",
                        "retry": "never",
                    },
                },
            }
        ],
    }


class MetricsHost:
    """通过 Kernel 交付只读操作，无需在 Core 安装实现模块。"""

    def describe(self) -> HostOffer:
        """返回提供的精确引用。"""
        return HostOffer(CONTRACT, (REF,))

    async def invoke(self, call: HostCall) -> dict:
        """仅在服务进程内执行并返回进程号。"""
        call.authorize()
        return {"length": len(call.arguments["text"]), "pid": os.getpid()}


async def run() -> None:
    """响应管理器生命周期，登记成功才发布执行器。"""
    async with connect_worker() as worker:
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        core = Subject("ghrah", config["executor_target"], "service").ref
        host = MetricsHost()
        domain = None

        def open_metrics(context: ProviderContext, path: str) -> dict:
            if path != "/" or context.principal != core:
                raise ProviderFault("ACCESS_DENIED", "需要 Core 调用", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": "metrics",
                "actions": [EXECUTE],
                "grant": identities.grant(core, "system", config["service_id"]),
            }

        async def publish() -> ProviderResult:
            nonlocal domain
            offer = host.describe()
            port = await worker.caller.open_receipt(
                "/scheme/ability/default", actions=[DECLARE, ACTION]
            )
            handle = port["handle_id"]
            try:
                payload = {"contract": offer.contract, "definition": definition()}
                result = await worker.caller.call(handle, DECLARE, payload)
                assert (result["package"], result["version"]) == (REF.package, REF.version)
                assert await worker.caller.call(handle, DECLARE, payload) == {
                    **result,
                    "changed": False,
                }
                bad = {**payload, "definition": {**definition(), "title": "修改已有版本"}}
                try:
                    await worker.caller.call(handle, DECLARE, bad)
                except RemoteError as exc:
                    assert exc.code == "ABILITY_VERSION_CONFLICT"
                else:
                    raise AssertionError("同版本异内容被接受")
                published = await worker.caller.call(
                    handle,
                    ACTION,
                    {
                        "contract": offer.contract,
                        "expected_revision": 0,
                        "refs": [asdict(ref) for ref in offer.refs],
                    },
                )
                assert published["revision"] == 1
                domain = port["domain_id"]
                return ProviderResult(published, "NO_EFFECT")
            finally:
                await worker.caller.close(handle)

        async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
            if action == "publish_executor":
                if context.principal != config["administrator"]:
                    raise ProviderFault("ACCESS_DENIED", "需要管理器", effect="NO_EFFECT")
                return await publish()

            def authorize() -> None:
                if (
                    context.principal != core
                    or domain is None
                    or context.caller_domain_id != domain
                    or action != EXECUTE
                    or args["ref"] != asdict(REF)
                ):
                    raise ProviderFault("ACCESS_DENIED", "调用域或成员无效", effect="NO_EFFECT")

            call = HostCall(
                REF,
                ManagedCallAddress.decode(args["address"]),
                args["arguments"],
                authorize,
                caller_domain_id=context.caller_domain_id,
            )
            return ProviderResult(await host.invoke(call), "NO_EFFECT")

        await Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_metrics,
            invoke_handler=invoke,
        ).serve()


if __name__ == "__main__":
    asyncio.run(run())
