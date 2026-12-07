# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受管组件共享的内核连接装配。"""

import argparse
import json
import os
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
    provider_fd: int, caller_fd: int
) -> AsyncIterator[tuple[Endpoint, KernelClient]]:
    """接管组件的两条 FD，只按受信启动环境选择 Caller 端点。"""
    async with AsyncExitStack() as resources:
        provider_wire = MessageConnection(resources.enter_context(Connection(provider_fd)))
        caller_wire = MessageConnection(resources.enter_context(Connection(caller_fd)))
        transport = os.environ.get(CALLER_IPC_ENV, "threaded")
        caller_factory = unix_endpoint_factory(transport, setting=CALLER_IPC_ENV)
        provider = AsyncEndpoint(provider_wire)
        resources.push_async_callback(provider.aclose)
        caller_endpoint = caller_factory(caller_wire)
        caller = KernelClient(RpcClient(caller_endpoint))
        resources.push_async_callback(caller.aclose)
        yield provider, caller


@asynccontextmanager
async def connect_worker() -> AsyncIterator[Worker]:
    """读取内核注入的参数，建立受管服务会话。"""
    parser = argparse.ArgumentParser(description="运行 ghrah 受管服务")
    for name in ("provider-fd", "caller-fd"):
        parser.add_argument(f"--{name}", type=int, required=True)
    for name in ("credential", "enrollment", "config-json"):
        parser.add_argument(f"--{name}", required=True)
    arguments = parser.parse_args()
    configuration = json.loads(arguments.config_json)
    async with worker_endpoints(arguments.provider_fd, arguments.caller_fd) as (endpoint, caller):
        await caller.hello(arguments.credential)
        yield Worker(endpoint, caller, arguments.enrollment, configuration)
