"""Init 与 Subject 之间的 Project Agent 管理入口。"""

import asyncio
import hmac
import json
import re
import secrets
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path

from .manifest import Distribution
from .services import ServiceManager


def _resource_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def configure(distribution: Distribution, path: Path) -> tuple[Distribution, str]:
    """只给发行版指定的 Subject 注入控制端点与一次启动的凭证。"""
    assert distribution.project_agents is not None
    subject = distribution.project_agents.subject
    token = secrets.token_hex(32)
    launches = []
    for record in distribution.host["launches"]:
        if record["key"] == subject:
            settings = json.loads(record["configuration"])
            settings["agent_control"] = {"path": str(path), "token": token}
            record = {**record, "configuration": json.dumps(settings)}
        launches.append(record)
    return replace(distribution, host={**distribution.host, "launches": launches}), token


async def _respond(
    manager: ServiceManager, token: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        try:
            async with asyncio.timeout(3):
                request = json.loads(await reader.readline())
            if (
                not isinstance(request, dict)
                or not isinstance(request.get("token"), str)
                or not hmac.compare_digest(request["token"], token)
                or not _resource_id(request.get("project_id"))
            ):
                raise ValueError("Project Agent 控制请求无效")
            action, project = request.get("action"), request["project_id"]
            if (
                action in ("start", "stop", "status")
                and request.keys() == {"token", "action", "project_id", "agent_id"}
                and _resource_id(request["agent_id"])
            ):
                result = await manager.project_agent(
                    action, {"project_id": project, "agent_id": request["agent_id"]}
                )
            elif (
                action == "statuses"
                and request.keys() == {"token", "action", "project_id", "agent_ids"}
                and isinstance(request["agent_ids"], list)
                and 1 <= len(request["agent_ids"]) <= 20
                and all(map(_resource_id, request["agent_ids"]))
            ):
                result = manager.project_agent_statuses(project, request["agent_ids"])
            else:
                raise ValueError("Project Agent 控制请求无效")
            response = {"ok": True, "result": result}
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            response = {"ok": False, "error": str(exc) or type(exc).__name__}
        writer.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")
        await writer.drain()
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


@asynccontextmanager
async def serve_agents(path: Path, token: str, manager: ServiceManager) -> AsyncIterator[None]:
    """在 Init 私有目录下开放受限的 Agent 控制通道。"""
    server = await asyncio.start_unix_server(
        lambda reader, writer: _respond(manager, token, reader, writer), path, limit=4096
    )
    path.chmod(0o600)
    try:
        yield
    finally:
        server.close()
        server.close_clients()
        await server.wait_closed()
        path.unlink(missing_ok=True)
