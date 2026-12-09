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
    monitor: asyncio.Task[None] | None,
    *,
    boot: asyncio.Task[None] | None = None,
) -> None:
    tasks = [
        asyncio.create_task(wait) for wait in (stop.wait(), disconnected.wait(), process.wait())
    ]
    try:
        pending = [*tasks, *(task for task in (monitor, boot) if task is not None)]
        await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        _check_supervision(disconnected, process, monitor)
        if boot is not None and boot.done():
            await boot
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _check_supervision(
    disconnected: asyncio.Event,
    process: asyncio.subprocess.Process,
    monitor: asyncio.Task[None] | None,
) -> None:
    if monitor is not None and monitor.done():
        if not monitor.cancelled():
            try:
                monitor.result()
            except Exception as exc:
                raise RuntimeError(f"服务监督失败：{exc}") from exc
        raise RuntimeError("服务监督提前退出")
    if process.returncode is not None or disconnected.is_set():
        raise RuntimeError("内核或控制连接提前退出")


async def _close_system(
    manager: ServiceManager, client: KernelClient, process: asyncio.subprocess.Process
) -> tuple[list[str], int]:
    try:
        async with asyncio.timeout(4):
            stopped = await manager.shutdown()
    finally:
        # 服务级收尾失败时，仍由内核核对并回收剩余域。
        async with asyncio.timeout(4):
            report = await client.shutdown(domain_order=[])
            exit_code = await process.wait()
        if exit_code != 0 or report["clean"] is not True:
            raise RuntimeError("内核退出结果未确认服务图已关闭")
    return stopped, exit_code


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
                        monitor = (
                            asyncio.create_task(manager.watch()) if distribution.services else None
                        )
                        failure = None
                        try:
                            if not stop.is_set():
                                boot = asyncio.create_task(
                                    manager.boot(
                                        distribution.initial,
                                        agent_subject=agent_policy.subject
                                        if agent_policy
                                        else None,
                                    )
                                )
                                try:
                                    await _wait_for_stop(
                                        stop, disconnected, process, monitor, boot=boot
                                    )
                                finally:
                                    boot.cancel()
                                    await asyncio.gather(boot, return_exceptions=True)
                            if control_socket is not None and not stop.is_set():
                                await stack.enter_async_context(
                                    serve_control(control_socket, manager)
                                )
                            services = None if stop.is_set() else await manager.snapshot()
                            if services is not None and not stop.is_set():
                                _check_supervision(disconnected, process, monitor)
                                phase = "running"
                                details = (
                                    {"services": services.services} if distribution.services else {}
                                )
                                emit(
                                    "ready",
                                    version=version,
                                    kernel_pid=process.pid,
                                    service_count=services.count,
                                    **details,
                                )
                                await _wait_for_stop(stop, disconnected, process, monitor)
                        except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error) as exc:
                            failure = exc
                        finally:
                            if monitor is not None:
                                monitor.cancel()
                                await asyncio.gather(monitor, return_exceptions=True)
                        if disconnected.is_set() or process.returncode is not None:
                            raise failure or RuntimeError("内核或控制连接提前退出")
                        failure_phase, phase = phase, "shutdown"
                        try:
                            stopped, exit_code = await _close_system(manager, client, process)
                        except (OSError, ValueError, RuntimeError, KeyError) as exc:
                            if failure is None:
                                raise
                            phase = failure_phase
                            raise RuntimeError(f"{failure}，收尾失败：{exc}") from exc
                        if failure is not None:
                            phase = failure_phase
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
        except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error) as exc:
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
