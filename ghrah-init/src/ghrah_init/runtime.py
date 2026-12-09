# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""建立内核控制会话，发布系统就绪与退出结果。"""

import asyncio
import json
import os
import secrets
import sqlite3
import sys
from contextlib import AsyncExitStack, ExitStack
from dataclasses import asdict
from multiprocessing import Pipe
from pathlib import Path
from tempfile import TemporaryDirectory

from ghrah_kernel.client import RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection

from .agent_control import configure, serve_agents
from .agent_intents import open_agent_intents
from .control import serve_control
from .manifest import Distribution
from .services import ServiceManager
from .subject_environment import PREFIX


def emit(event: str, **details: object) -> None:
    """向调用者写入一条生命周期事件。"""
    print(json.dumps({"event": event, **details}, ensure_ascii=False), flush=True)


async def _wait_for_stop(
    stop: asyncio.Event,
    disconnected: asyncio.Event,
    process: asyncio.subprocess.Process,
    monitor: asyncio.Task | None,
) -> None:
    tasks = [
        asyncio.create_task(wait) for wait in (stop.wait(), disconnected.wait(), process.wait())
    ]
    try:
        await asyncio.wait(
            [*tasks, monitor] if monitor is not None else tasks,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if monitor is not None and monitor.done():
            await monitor
            raise RuntimeError("服务监督提前退出")
        if process.returncode is not None or disconnected.is_set():
            raise RuntimeError("内核或控制连接提前退出")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _reap_kernel(process: asyncio.subprocess.Process) -> None:
    try:
        await asyncio.wait_for(process.wait(), timeout=2)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await asyncio.wait_for(process.wait(), timeout=2)


async def run_empty_system(version: str, stop: asyncio.Event) -> int:
    """运行空服务图，确认内核退出后返回状态。"""
    subject = Subject("ghrah", "init", "service")
    identities = StaticIdentityConfig((subject,), (), (), (), GrantLifetime("instance"))
    host = {
        "identities": identities.to_dict(),
        "launches": [],
        "callers": {"control": asdict(identities.bind(subject.ref, None))},
    }
    return await run_system(Distribution(version, (), {}, host), stop)


async def run_system(
    distribution: Distribution, stop: asyncio.Event, *, control_socket: Path | None = None
) -> int:
    """运行发行版服务图并核对全局关闭回执。"""
    version = distribution.version
    phase = "startup"
    process = None
    with ExitStack() as resources:
        try:
            root = Path(resources.enter_context(TemporaryDirectory(prefix="ghrah-init-")))
            agent_socket = root / "agents.sock"
            agent_token = None
            agent_policy = distribution.project_agents
            agent_intents = None
            if agent_policy is not None:
                distribution, agent_token = configure(distribution, agent_socket)
                agent_intents = resources.enter_context(open_agent_intents(agent_policy.data_dir))
            configuration = root / "host.json"
            configuration.write_text(json.dumps(distribution.host), encoding="utf-8")
            credential = secrets.token_hex(16)
            control, kernel_control = Pipe()
            with control, kernel_control:
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "ghrah_kernel",
                    "_kernel",
                    "--control-fd",
                    str(kernel_control.fileno()),
                    "--control-token",
                    credential,
                    "--config",
                    str(configuration),
                    "--report",
                    str(root / "kernel.json"),
                    f"--distribution-version={version}",
                    pass_fds=(kernel_control.fileno(),),
                    env={
                        key: value
                        for key, value in os.environ.items()
                        if not key.startswith(PREFIX)
                    },
                    start_new_session=True,
                )
                kernel_control.close()
                disconnected = asyncio.Event()
                rpc = RpcClient(AsyncEndpoint(MessageConnection(control)))
                rpc.failure_handler = disconnected.set
                client = KernelClient(rpc)
                try:
                    async with asyncio.timeout(5):
                        session = await client.hello(credential, requires_ns_root=False)
                        snapshot = await client.process_snapshot()
                    if (
                        session["kernel_pid"] != process.pid
                        or session["version"] != version
                        or not session["proc_handle"]
                        or session["ns_root_handle"] is not None
                        or snapshot["domains"] != []
                        or process.returncode is not None
                        or disconnected.is_set()
                    ):
                        raise RuntimeError("内核未确认空服务图就绪")
                    manager = ServiceManager(
                        client,
                        distribution.services,
                        agent_policy.template if agent_policy else None,
                        agent_intents,
                        distribution.names,
                    )
                    async with AsyncExitStack() as stack:
                        if agent_token:
                            await stack.enter_async_context(
                                serve_agents(agent_socket, agent_token, manager)
                            )
                        for key in distribution.initial:
                            if stop.is_set():
                                break
                            await manager.enable(key)
                        if agent_policy is not None:
                            await manager.restore_agents(agent_policy.subject, stop)
                        if control_socket is not None:
                            await stack.enter_async_context(serve_control(control_socket, manager))
                        monitor = (
                            asyncio.create_task(manager.watch()) if distribution.services else None
                        )
                        failure = None
                        try:
                            if not stop.is_set():
                                phase = "running"
                                details = (
                                    {"services": manager.status()} if distribution.services else {}
                                )
                                emit(
                                    "ready",
                                    version=version,
                                    kernel_pid=process.pid,
                                    service_count=len(manager.running),
                                    **details,
                                )
                            await _wait_for_stop(stop, disconnected, process, monitor)
                        except RuntimeError as exc:
                            if distribution.names is None or disconnected.is_set():
                                raise
                            failure = exc
                        finally:
                            if monitor is not None:
                                monitor.cancel()
                                await asyncio.gather(monitor, return_exceptions=True)
                        phase = "shutdown"
                        stopped = await manager.shutdown()
                        async with asyncio.timeout(5):
                            report = await client.shutdown(domain_order=[])
                            exit_code = await process.wait()
                        if exit_code != 0 or report["clean"] is not True:
                            raise RuntimeError("内核退出结果未确认服务图已关闭")
                        if failure is not None:
                            phase = "running"
                            raise failure
                finally:
                    await client.aclose()
            details = {"services_stopped": stopped} if distribution.services else {}
            emit(
                "stopped",
                kernel_pid=process.pid,
                kernel_exit_code=exit_code,
                service_count=0,
                **details,
            )
            return 0
        except (OSError, RuntimeError, KeyError, sqlite3.Error) as exc:
            error = str(exc) or type(exc).__name__
            if process is not None:
                try:
                    await _reap_kernel(process)
                except OSError as cleanup_error:
                    error += f"，内核回收未确认：{cleanup_error or type(cleanup_error).__name__}"
            emit(
                "failed",
                phase=phase,
                error=error,
                kernel_pid=process.pid if process else None,
                kernel_exit_code=process.returncode if process else None,
            )
            return 1
