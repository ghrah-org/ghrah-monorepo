# SPDX-License-Identifier: Apache-2.0

"""接管独立 Kernel 进程与本轮的管理连接。"""

import asyncio
import os
from contextlib import ExitStack
from multiprocessing import Pipe
from pathlib import Path
from typing import Protocol

from ghrah_kernel.client import RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection

from . import native_kernel
from .kernel_entry import KernelEntry, NativeKernelEntry, PythonKernelEntry
from .manifest import Distribution
from .subject_environment import PREFIX


class KernelProcess(Protocol):
    """Init 在启动、等待和失败回收时依赖的进程接口。"""

    @property
    def pid(self) -> int: ...

    @property
    def returncode(self) -> int | None: ...

    async def wait(self) -> int: ...

    def kill(self) -> None: ...


def _kernel_arguments(
    kernel: KernelEntry, configuration: Path, report: Path, version: str
) -> tuple[str, list[str]]:
    if isinstance(kernel, PythonKernelEntry):
        executable, prefix = kernel.interpreter, ["-m", kernel.module]
    elif isinstance(kernel, NativeKernelEntry) and os.name != "nt":
        native_kernel.check_program(kernel)
        executable, prefix = str(kernel.path), []
    else:
        raise ValueError("不支持的内核启动入口")
    return executable, [
        *prefix,
        "_kernel",
        "--config",
        str(configuration),
        "--report",
        str(report),
        f"--distribution-version={version}",
    ]


async def launch_kernel(
    resources: ExitStack,
    root: Path,
    configuration: Path,
    version: str,
    credential: str,
    *,
    kernel: KernelEntry,
) -> tuple[KernelProcess, RpcClient]:
    """按已核验入口启动内核，显式交付管理连接并将资源移交给 Init。"""
    executable, arguments = _kernel_arguments(kernel, configuration, root / "kernel.json", version)
    environment = {
        key: value for key, value in os.environ.items() if not key.upper().startswith(PREFIX)
    }
    if os.name == "nt":
        from ghrah_kernel.windows_pipe import (
            PipeMessages,
            connect_pipe,
            pipe_address,
            pipe_listener,
        )
        from ghrah_kernel.windows_process import WindowsProcess, python_command

        address = pipe_address()
        server = resources.enter_context(pipe_listener(address))
        with connect_pipe(address) as child:
            server.accept()
            process = resources.enter_context(
                WindowsProcess(
                    python_command(
                        ["-I", *arguments, "--control-handle", str(child.handle)], environment
                    ),
                    environment,
                    child.handle,
                )
            )
        wire = PipeMessages(server)
        # 只有被显式交付句柄的内核进程能够接收本轮凭证。
        wire.send(credential.encode("ascii"))
        return process, RpcClient(AsyncEndpoint(wire))
    if isinstance(kernel, NativeKernelEntry):
        for key in ("LD_PRELOAD", "LD_AUDIT", "LD_LIBRARY_PATH"):
            environment.pop(key, None)
    control, kernel_control = Pipe()
    resources.enter_context(control)
    with kernel_control:
        process = await asyncio.create_subprocess_exec(
            executable,
            *arguments,
            "--control-fd",
            str(kernel_control.fileno()),
            "--control-token",
            credential,
            pass_fds=(kernel_control.fileno(),),
            env=environment,
            start_new_session=True,
        )
    return process, RpcClient(AsyncEndpoint(MessageConnection(control)))


async def handshake(
    distribution: Distribution,
    process: KernelProcess,
    client: KernelClient,
    credential: str,
    disconnected: asyncio.Event,
    diagnostics: dict,
) -> None:
    """在同一就绪期限内验明管理会话并读取首个进程快照。"""
    entry = distribution.kernel
    async with asyncio.timeout(5):
        session = await client.hello(credential, requires_ns_root=False, accept_exit_ack=True)
        if (
            session["kernel_pid"] != process.pid
            or session["version"] != distribution.version
            or not session["proc_handle"]
            or session["ns_root_handle"] is not None
        ):
            raise RuntimeError("内核握手身份或管理权限不符")
        if isinstance(entry, NativeKernelEntry):
            native_kernel.check_session(
                entry, process.pid, session, distribution.host["callers"]["control"]["principal"]
            )
            diagnostics.clear()
            diagnostics["kernel"] = native_kernel.identity()
        snapshot = await client.process_snapshot()
        if snapshot["domains"] != [] or process.returncode is not None or disconnected.is_set():
            raise RuntimeError("内核未确认空服务图就绪")
        if isinstance(entry, NativeKernelEntry):
            diagnostics["handshake"] = native_kernel.handshake_receipt(session, snapshot)
