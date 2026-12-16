# SPDX-License-Identifier: Apache-2.0

"""为 Windows 受管组件分发启动材料并核对两条 E1 连接。"""

import asyncio
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from .endpoint import AsyncEndpoint, Endpoint
from .launch import LaunchRecord
from .windows_pipe import PipeMessages, WindowsPipe, connect_pipe, pipe_address, pipe_listener
from .windows_process import WindowsProcess, python_command

BOOTSTRAP_LIMIT = 128 * 1024
_CONNECT_MS = 5000


def _open_suspended(
    command: list[str],
    env: dict[str, str],
    bootstrap_name: str,
    provider_name: str,
    caller_name: str,
) -> tuple[WindowsProcess, WindowsPipe, WindowsPipe, WindowsPipe]:
    """同步完成监听、接纳与挂起进程创建；调用方放进线程执行。

    Win32 的 ``ConnectNamedPipe``、``CreateProcess`` 与 ``bootstrap.accept`` 都
    是阻塞调用，放在内核事件循环里会在冷启动时把监督快照等待拖过预算。
    """
    resources = ExitStack()
    try:
        bootstrap = resources.enter_context(pipe_listener(bootstrap_name))
        provider = resources.enter_context(pipe_listener(provider_name))
        caller = resources.enter_context(pipe_listener(caller_name))
        with connect_pipe(bootstrap_name, overlapped=False) as inherited:
            bootstrap.accept(timeout=_CONNECT_MS)
            process = resources.enter_context(
                WindowsProcess(command, env, inherited.handle, bootstrap=True)
            )
        resources.pop_all()
        return process, bootstrap, provider, caller
    except BaseException:
        resources.close()
        raise


async def launch_worker(
    record: LaunchRecord, credential: str, enrollment: str
) -> tuple[WindowsProcess, Endpoint, PipeMessages]:
    """启动 Job 内的受管组件，经专用 stdin 管道交付受信启动材料。"""
    bootstrap_name, provider_name, caller_name = (pipe_address() for _ in range(3))
    payload = (
        json.dumps(
            {
                "provider": provider_name,
                "caller": caller_name,
                "credential": credential,
                "enrollment": enrollment,
                "configuration": json.loads(record.configuration),
            },
            ensure_ascii=False,
        ).encode("utf-8")
        + b"\n"
    )
    if len(payload) > BOOTSTRAP_LIMIT:
        raise ValueError("Windows 受管启动记录超过大小限制")
    env = {**os.environ, **dict(record.environment)}
    command = [*record.command, "--windows-bootstrap"]
    if record.module is not None and Path(record.executable) == Path(sys.executable):
        command = python_command(command[1:], env)
    resources = ExitStack()
    try:
        # 阻塞的 Win32 启动步骤统一在线程里完成，内核事件循环保持可调度。
        process, bootstrap, provider, caller = await asyncio.to_thread(
            _open_suspended, command, env, bootstrap_name, provider_name, caller_name
        )
        resources.enter_context(process)
        resources.enter_context(bootstrap)
        resources.enter_context(provider)
        resources.enter_context(caller)
        await asyncio.to_thread(bootstrap.write, payload, timeout=_CONNECT_MS)
        # 两边的接纳都完成或超时后再交付端点，失败时资源栈回收 Job 与句柄。
        async with asyncio.TaskGroup() as accepting:
            accepting.create_task(asyncio.to_thread(provider.accept, timeout=_CONNECT_MS))
            accepting.create_task(asyncio.to_thread(caller.accept, timeout=_CONNECT_MS))
        if process.returncode is not None or any(
            pipe.client_pid() != process.pid for pipe in (provider, caller)
        ):
            raise PermissionError("Windows 受管管道的实际连接进程与启动记录不匹配")
        resources.pop_all()
        return process, AsyncEndpoint(PipeMessages(provider)), PipeMessages(caller)
    except BaseException:
        await asyncio.to_thread(resources.close)
        raise
