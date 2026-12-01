# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受管组件共享的内核连接装配。"""

import argparse
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from multiprocessing.connection import Connection

from .client import RpcClient
from .endpoint import AsyncEndpoint
from .kernel_client import KernelClient
from .wire import MessageConnection


@dataclass(slots=True)
class Worker:
    """受管组件自身的 Provider 端点、调用端点与受信设置。"""

    endpoint: AsyncEndpoint
    caller: KernelClient
    enrollment: str
    configuration: dict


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
    endpoint = AsyncEndpoint(MessageConnection(Connection(arguments.provider_fd)))
    caller = KernelClient(
        RpcClient(AsyncEndpoint(MessageConnection(Connection(arguments.caller_fd))))
    )
    try:
        await caller.hello(arguments.credential)
        yield Worker(endpoint, caller, arguments.enrollment, configuration)
    finally:
        try:
            await caller.aclose()
        finally:
            await endpoint.aclose()
