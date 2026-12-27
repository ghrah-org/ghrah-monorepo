# SPDX-License-Identifier: Apache-2.0
"""隔离的受管进程图，仅使用已装配内核和代内 SDK 的普通 invoke、wait 和 close。"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

sys.path.insert(0, str(Path(__file__).resolve().parent))
from traffic import schedule  # noqa: E402

if TYPE_CHECKING:
    from ghrah_service_manager.manifest import Distribution

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
    {"name": "echo", "contract": "performance.echo/v1", "actions": ["echo"]},
]


def distribution_for(plan: Path, original: Distribution, out: Path, case: dict) -> Distribution:
    """挂载独立提供者，每个入口仅授予指定调用者。"""
    from ghrah_service_manager.manifest import _assemble_manifest, _python_caller_modes

    names = json.loads(plan.read_bytes())["services"]["names"]
    providers = {
        "names": {
            "provider": names["provider"],
            "kind": names["kind"],
            "launch": {"module": names["entry"]["module"]},
            "schemes": names["schemes"],
        }
    }
    targets = [f"echo-{i}" for i in range(case["targets"])]
    settings = {}
    for key in [*targets, "caller"]:
        settings[key] = dict(
            out=str(out), targets=targets, delay=case["delay"], sizes=case["sizes"], cap=case["cap"]
        )
        providers[key] = dict(
            provider=key,
            kind=key,
            requires_ready=["names"],
            launch=dict(
                module=None,
                executable=sys.executable,
                arguments=("-IB", str(Path(__file__).resolve())),
            ),
            schemes={
                s["name"]: dict(contract=s["contract"], actions=s["actions"]) for s in SCHEMES
            },
            bindings={
                "echo": dict(
                    path="/bench/" + key, scheme="echo", scope="system", namespace="system"
                )
            },
        )
    raw = dict(
        version=original.version,
        services=list(providers.keys()),
        settings=settings,
        access=[dict(subject="caller", resource=k, actions=["echo"]) for k in targets],
    )
    modes = _python_caller_modes(raw, providers)
    for k in settings:
        modes[k] = modes["names"]
    return _assemble_manifest(
        plan, raw, providers, modes, None, kernel=original.kernel, names_service=original.names
    )


async def _drive(caller, config):
    out = Path(config["out"])
    handles = [await caller.open("/bench/" + k, actions=["echo"]) for k in config["targets"]]
    sizes = config["sizes"]
    bodies = ["x" * s for s in sizes]

    async def echo(i):
        body = bodies[i % len(bodies)]
        val = await caller.call(handles[i % len(handles)], "echo", body)
        assert val == body

    for i in range(max(len(handles), len(bodies))):
        await echo(i)
    (out / "opened").write_text(os.environ["GHRAH_PYTHON_CALLER_IPC"])
    while not (out / "plan.json").exists():
        await asyncio.sleep(0.01)
    steps = json.loads((out / "plan.json").read_bytes())["steps"]
    await schedule(out, steps, echo, config["cap"])
    for handle in handles:
        await caller.close(handle)
    (out / "done").touch()


async def _worker():
    async with connect_worker() as worker:
        config = worker.configuration
        driver = None

        def open_entry(context, path):
            grant = config["entry_grants"].get(context.principal)
            if not grant or path != "/":
                raise ProviderFault("ACCESS_DENIED", "无授权", effect="NO_EFFECT")
            return dict(
                result="opened",
                provider_object_id="echo",
                actions=["echo"],
                grant={**grant, "expiry": float("inf")},
            )

        async def invoke(context, action, arguments):
            nonlocal driver
            if action == "ready":
                if config["service_id"] == "caller" and driver is None:
                    driver = asyncio.create_task(_drive(worker.caller, config))
                return ProviderResult({"status": "ready"}, "NO_EFFECT")
            if config["delay"]:
                await asyncio.sleep(config["delay"])
            return ProviderResult(arguments, "NO_EFFECT")

        await Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_entry,
            invoke_handler=invoke,
        ).serve()
        if driver is not None:
            await driver


if __name__ == "__main__":
    asyncio.run(_worker())
