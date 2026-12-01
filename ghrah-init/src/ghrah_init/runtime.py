# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""建立内核控制会话，发布系统就绪与退出结果。"""

import asyncio
import json
import secrets
import sys
from contextlib import ExitStack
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


def emit(event: str, **details: object) -> None:
    """向调用者写入一条生命周期事件。"""
    print(json.dumps({"event": event, **details}, ensure_ascii=False), flush=True)


def _write_kernel_configuration(path: Path) -> None:
    subject = Subject("ghrah", "init", "service")
    identities = StaticIdentityConfig((subject,), (), (), (), GrantLifetime("instance"))
    path.write_text(
        json.dumps(
            {
                "identities": identities.to_dict(),
                "launches": [],
                "callers": {"control": asdict(identities.bind(subject.ref, None))},
            }
        ),
        encoding="utf-8",
    )


async def _wait_for_stop(
    stop: asyncio.Event, disconnected: asyncio.Event, process: asyncio.subprocess.Process
) -> None:
    tasks = [
        asyncio.create_task(wait) for wait in (stop.wait(), disconnected.wait(), process.wait())
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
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
    phase = "startup"
    process = None
    with ExitStack() as resources:
        try:
            root = Path(resources.enter_context(TemporaryDirectory(prefix="ghrah-init-")))
            configuration = root / "host.json"
            _write_kernel_configuration(configuration)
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
                    if not stop.is_set():
                        phase = "running"
                        emit("ready", version=version, kernel_pid=process.pid, service_count=0)
                    await _wait_for_stop(stop, disconnected, process)
                    phase = "shutdown"
                    async with asyncio.timeout(5):
                        report = await client.shutdown(domain_order=[])
                        exit_code = await process.wait()
                    if exit_code != 0 or report["clean"] is not True or report["domain_count"] != 0:
                        raise RuntimeError("内核退出结果未确认空服务图已关闭")
                finally:
                    await client.aclose()
            emit("stopped", kernel_pid=process.pid, kernel_exit_code=exit_code, service_count=0)
            return 0
        except (OSError, RuntimeError, KeyError) as exc:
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
