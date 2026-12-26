# SPDX-License-Identifier: Apache-2.0
"""由内核创建的独立 Python 调用方与提供方，检查真实调用者及原字节。"""

import asyncio
import json
from dataclasses import asdict
from pathlib import Path

from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
    {"name": "probe", "contract": "experiment.sdk-probe/v1", "actions": ["echo"]},
]


async def main() -> None:
    """就绪时访问已经登记的服务，并为其他语言的调用方提供回显。"""
    async with connect_worker() as worker:
        config = worker.configuration

        def open_entry(context, path):
            grant = config["entry_grants"].get(context.principal)
            if not grant or path != "/":
                raise ProviderFault("ACCESS_DENIED", "缺少入口授权", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": "probe",
                "actions": ["echo"],
                "grant": {**grant, "expiry": float("inf")},
            }

        async def invoke(context, action, arguments):
            if action == "echo":
                return ProviderResult(
                    {
                        "id": arguments["id"],
                        "data": arguments["data"],
                        "service": config["service_id"],
                        "principal": context.principal,
                    },
                    "NO_EFFECT",
                )
            target = config["target"]
            request = f"python-to-{target}"
            caller = worker.caller
            handle = await caller.open("/sdk-probe/" + target, actions=["echo"])
            try:
                call = await caller.invoke(
                    handle, "echo", {"id": request, "data": "AAH/QA==", "principal": "untrusted"}
                )
                try:
                    receipt = await caller.wait(call)
                finally:
                    await caller.close(call)
            finally:
                await caller.close(handle)
            (Path(config["exchange"]) / "receipt.json").write_text(json.dumps(asdict(receipt)))
            return ProviderResult({"status": "ready"}, "NO_EFFECT")

        await Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_entry,
            invoke_handler=invoke,
        ).serve()


if __name__ == "__main__":
    asyncio.run(main())
