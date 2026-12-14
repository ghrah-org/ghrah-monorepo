# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受管组件共享的内核连接装配。"""

import argparse
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from multiprocessing.connection import Connection

from .client import RpcClient
from .endpoint import AsyncEndpoint, Endpoint, unix_endpoint_factory
from .kernel_client import KernelClient
from .wire import MessageConnection

CALLER_IPC_ENV = "GHRAH_PYTHON_CALLER_IPC"


@dataclass(slots=True)
class Worker:
    """受管组件自身的 Provider 端点、调用端点与受信设置。"""

    endpoint: Endpoint
    caller: KernelClient
    enrollment: str
    configuration: dict


@asynccontextmanager
async def worker_endpoints(
    provider_fd: int | str, caller_fd: int | str
) -> AsyncIterator[tuple[Endpoint, KernelClient]]:
    """接管组件的两条连接，只按受信启动环境选择端点。"""
    async with AsyncExitStack() as resources:
        if isinstance(provider_fd, str) and isinstance(caller_fd, str) and os.name == "nt":
            from .windows_pipe import PipeMessages, connect_pipe

            provider_wire = PipeMessages(resources.enter_context(connect_pipe(provider_fd)))
            caller_wire = PipeMessages(resources.enter_context(connect_pipe(caller_fd)))
        elif isinstance(provider_fd, int) and isinstance(caller_fd, int) and os.name != "nt":
            provider_wire = MessageConnection(resources.enter_context(Connection(provider_fd)))
            caller_wire = MessageConnection(resources.enter_context(Connection(caller_fd)))
        else:
            raise ValueError("受管连接地址与本机平台不匹配")
        transport = os.environ.get(CALLER_IPC_ENV, "threaded")
        caller_factory = unix_endpoint_factory(transport, setting=CALLER_IPC_ENV)
        provider = AsyncEndpoint(provider_wire)
        resources.push_async_callback(provider.aclose)
        caller_endpoint = caller_factory(caller_wire)
        caller = KernelClient(RpcClient(caller_endpoint))
        resources.push_async_callback(caller.aclose)
        yield provider, caller


@asynccontextmanager
async def connect_worker(
    *,
    requires_ns_root: bool = True,
    accept_channels: bool = False,
    accept_shared_mapping: bool = False,
    rpc_payload_directions: tuple[str, ...] = (),
) -> AsyncIterator[Worker]:
    """读取内核注入的参数，建立受管服务会话。"""
    parser = argparse.ArgumentParser(description="运行 ghrah 受管服务")
    if os.name == "nt":
        parser.add_argument("--windows-bootstrap", action="store_true", required=True)
        parser.parse_args()
        from .windows_worker import BOOTSTRAP_LIMIT

        with sys.stdin.buffer as startup:
            line = startup.readline(BOOTSTRAP_LIMIT + 1)
        if len(line) > BOOTSTRAP_LIMIT or not line.endswith(b"\n"):
            raise ValueError("Windows 受管启动记录超限或已截断")
        launch = json.loads(line)
        provider, caller_address = launch["provider"], launch["caller"]
        credential, enrollment = launch["credential"], launch["enrollment"]
        configuration = launch["configuration"]
        if (
            not all(
                isinstance(value, str) and value
                for value in (provider, caller_address, credential, enrollment)
            )
            or provider == caller_address
            or not isinstance(configuration, dict)
        ):
            raise ValueError("无效的 Windows 受管启动记录")
    else:
        for name in ("provider-fd", "caller-fd"):
            parser.add_argument(f"--{name}", type=int, required=True)
        for name in ("credential", "enrollment", "config-json"):
            parser.add_argument(f"--{name}", required=True)
        arguments = parser.parse_args()
        provider, caller_address = arguments.provider_fd, arguments.caller_fd
        credential, enrollment = arguments.credential, arguments.enrollment
        configuration = json.loads(arguments.config_json)
    async with worker_endpoints(provider, caller_address) as (endpoint, caller):
        await caller.hello(
            credential,
            requires_ns_root=requires_ns_root,
            accept_channels=accept_channels,
            accept_shared_mapping=accept_shared_mapping,
            rpc_payload_directions=rpc_payload_directions,
        )
        yield Worker(endpoint, caller, enrollment, configuration)
