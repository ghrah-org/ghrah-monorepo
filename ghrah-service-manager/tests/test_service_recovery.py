# SPDX-License-Identifier: Apache-2.0
"""独立进程中复核自动重试、启动期限和人工取消。"""

import asyncio
import os
import signal

from test_startup import _service_command, read_event, read_result, service_manifest, start_init

recovery_manifest = service_manifest

_INJECT = """
import asyncio
from dataclasses import replace
import fixture_runtime
from ghrah_service_manager.recovery import StartPolicy
from ghrah_service_manager.services import ServiceManager

load = fixture_runtime.load_manifest
def configure(path):
    distribution = load(path)
    distribution.services["observer"] = replace(
        distribution.services["observer"],
        start_policy=StartPolicy(timeout_ms=750, delay_ms=500, max_attempts=2),
    )
    return distribution
fixture_runtime.load_manifest = configure

previous = ServiceManager._hook
first = True
async def wait_once(self, key, action, args, *instance):
    global first
    if first and key == "observer" and action == "ready":
        first = False
        await asyncio.Event().wait()
    return await previous(self, key, action, args, *instance)
ServiceManager._hook = wait_once
raise SystemExit(fixture_runtime.main())
"""


async def _status(path):
    data = await _service_command("ghrah-servicectl", path, "status")
    return data["result"]["observer"]


async def test_start_deadline_and_retry_budget(recovery_manifest, tmp_path):
    socket = tmp_path / "ctl.sock"
    async with start_init(recovery_manifest, inject=_INJECT, control=socket) as process:
        ready = await read_event(process)
        assert ready["event"] == "ready", ready
        observer = await _status(socket)
        assert observer["restart_attempts"] == 1
        assert observer["last_failure"] == "服务启动超时"
        os.kill(observer["pid"], signal.SIGKILL)
        async with asyncio.timeout(8):
            while True:
                current = await _status(socket)
                if current["phase"] == "ready" and current["pid"] != observer["pid"]:
                    break
                await asyncio.sleep(0.05)
        assert current["restart_attempts"] == 2
        os.kill(current["pid"], signal.SIGKILL)
        async with asyncio.timeout(8):
            while (failed := await _status(socket))["phase"] != "failed":
                await asyncio.sleep(0.05)
        assert failed["restart_attempts"] == 2 and failed["next_retry_in_ms"] is None
        assert failed["pid"] is None
        manual = await _service_command("ghrah-servicectl", socket, "start", "observer")
        assert manual["result"]["phase"] == "ready"
        assert manual["result"]["restart_attempts"] == 0
        process.terminate()
        await read_result(process, 0)


async def test_stop_cancels_observer_backoff(recovery_manifest, tmp_path):
    socket = tmp_path / "ctl.sock"
    inject = _INJECT.replace("delay_ms=500", "delay_ms=1000").replace(
        "first = True", "first = False"
    )
    async with start_init(recovery_manifest, inject=inject, control=socket) as process:
        assert (await read_event(process))["event"] == "ready"
        os.kill((await _status(socket))["pid"], signal.SIGKILL)
        async with asyncio.timeout(8):
            while (await _status(socket))["phase"] != "restart_wait":
                await asyncio.sleep(0.05)
        await _service_command("ghrah-servicectl", socket, "stop", "observer")
        await asyncio.sleep(1.1)
        stopped = await _status(socket)
        assert (stopped["phase"], stopped["pid"], stopped["next_retry_in_ms"]) == (
            "stopped",
            None,
            None,
        )
        process.terminate()
        await read_result(process, 0)
