# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""同一运行实例的本地管理入口。"""

import argparse
import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from .services import ServiceManager


async def _respond(
    manager: ServiceManager, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        async with asyncio.timeout(3):
            request = json.loads(await reader.readline())
        if request == {"action": "status"}:
            async with manager.lock:
                result = manager.status()
        elif (
            isinstance(request, dict)
            and request.keys() == {"action", "service"}
            and request["action"] in ("enable", "disable")
            and isinstance(request["service"], str)
        ):
            operation = manager.enable if request["action"] == "enable" else manager.disable
            result = await operation(request["service"])
        else:
            raise ValueError("管理操作须为 status、enable 或 disable")
        response = {"ok": True, "result": result}
    except (ValueError, OSError, RuntimeError) as exc:
        response = {"ok": False, "error": str(exc) or type(exc).__name__}
    try:
        writer.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


@asynccontextmanager
async def serve_control(path: Path, manager: ServiceManager) -> AsyncIterator[None]:
    """开放仅本地所有者可用的管理套接字。"""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        try:
            path.chmod(0o600)
            server = await asyncio.start_unix_server(
                lambda reader, writer: _respond(manager, reader, writer),
                sock=listener,
                limit=4096,
            )
            try:
                yield
            finally:
                server.close()
                server.close_clients()
                await server.wait_closed()
        finally:
            path.unlink(missing_ok=True)


async def _request(path: Path, action: str, service: str | None) -> dict:
    request = {"action": action}
    if service is not None:
        request["service"] = service
    async with asyncio.timeout(15):
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            writer.write(json.dumps(request).encode() + b"\n")
            await writer.drain()
            return json.loads(await reader.readline())
        finally:
            writer.close()
            await writer.wait_closed()


def main() -> int:
    """向已启动的 Init 发送管理请求，并输出其 JSON 回执。"""
    parser = argparse.ArgumentParser(description="管理正在运行的 ghrah 服务")
    parser.add_argument("--socket", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    for action in ("enable", "disable"):
        commands.add_parser(action).add_argument("service")
    arguments = parser.parse_args()
    try:
        result = asyncio.run(
            _request(arguments.socket, arguments.action, getattr(arguments, "service", None))
        )
    except (OSError, ValueError) as exc:
        result = {"ok": False, "error": str(exc) or type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1
