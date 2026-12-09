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
        if (
            not isinstance(request, dict)
            or type(request.get("version")) is not int
            or request["version"] != 2
        ):
            raise ValueError("需要服务管理协议版本 2")
        response = {"ok": True, "result": await _dispatch_v2(manager, request)}
    except (ValueError, OSError, RuntimeError) as exc:
        response = {"ok": False, "error": str(exc) or type(exc).__name__}
    response["version"] = 2
    try:
        writer.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


async def _dispatch_v2(manager: ServiceManager, request: dict) -> dict:
    action = request.get("action")
    if action == "status" and request.keys() == {"version", "action"}:
        return manager.runtime_status()
    if (
        action in ("start", "stop", "enable", "disable")
        and request.keys() == {"version", "action", "service"}
        and isinstance(request["service"], str)
        and request["service"]
    ):
        key = request["service"]
        if action in ("enable", "disable"):
            return await manager.set_boot_policy(key, action == "enable")
        return await (manager.start if action == "start" else manager.stop)(key)
    raise ValueError("协议 v2 支持 status、start、stop、enable 和 disable")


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
    request = {"version": 2, "action": action}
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


def service_main() -> int:
    """通过显式套接字发送服务管理命令。"""
    parser = argparse.ArgumentParser(description="管理正在运行的 ghrah 服务")
    parser.add_argument("--socket", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    for action in ("start", "stop", "enable", "disable"):
        commands.add_parser(action).add_argument("service")
    arguments = parser.parse_args()
    try:
        result = asyncio.run(
            _request(
                arguments.socket,
                arguments.action,
                getattr(arguments, "service", None),
            )
        )
        if not isinstance(result, dict) or result.get("version") != 2:
            raise ValueError("目标服务管理器不支持管理协议版本 2")
    except (OSError, ValueError) as exc:
        result = {"ok": False, "error": str(exc) or type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1
