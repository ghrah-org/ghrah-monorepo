# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import socket
import sys

import pytest

from ghrah_kernel.endpoint import AsyncEndpoint, NonblockingEndpoint
from ghrah_kernel.worker import CALLER_IPC_ENV, worker_endpoints


@pytest.mark.parametrize(
    ("mode", "caller_type"),
    [
        ("threaded", AsyncEndpoint),
        pytest.param(
            "nonblocking",
            NonblockingEndpoint,
            marks=pytest.mark.skipif(sys.platform != "linux", reason="验证 Linux Caller 端点"),
        ),
    ],
)
async def test_worker_switches_only_the_caller_fd_with_threaded_peers(
    mode, caller_type, monkeypatch
):
    monkeypatch.setenv(CALLER_IPC_ENV, mode)
    provider_socket, kernel_provider = socket.socketpair()
    caller_socket, kernel_caller = socket.socketpair()
    with provider_socket, caller_socket, kernel_provider, kernel_caller:
        kernel_provider.setblocking(False)
        kernel_caller.setblocking(False)
        loop = asyncio.get_running_loop()
        async with (
            asyncio.timeout(5),
            worker_endpoints(provider_socket.detach(), caller_socket.detach()) as (
                provider,
                caller,
            ),
        ):
            assert type(provider) is AsyncEndpoint
            assert type(caller.rpc.endpoint) is caller_type
            await loop.sock_sendall(kernel_provider, b"\x00\x00\x00\x08provider")
            await loop.sock_sendall(kernel_caller, b"\x00\x00\x00\x06caller")
            assert await provider.receive() == b"provider"
            assert await caller.rpc.endpoint.receive() == b"caller"

        assert await loop.sock_recv(kernel_provider, 1) == b""
        assert await loop.sock_recv(kernel_caller, 1) == b""
