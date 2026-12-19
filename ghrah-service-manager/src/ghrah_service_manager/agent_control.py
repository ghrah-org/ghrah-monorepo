"""Init 与 Subject 之间的 Project Agent 管理入口。"""

import hmac
import json
import secrets
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from .agent_intents import resource_id as _resource_id
from .control_transport import serve_lines
from .manifest import Distribution
from .services import ServiceManager


def configure(distribution: Distribution, path: Path | str) -> tuple[Distribution, str]:
    """只给发行版指定的 Subject 注入控制端点与一次启动的凭证。"""
    assert distribution.project_agents is not None
    subject = distribution.project_agents.subject
    if sum(record["key"] == subject for record in distribution.host["launches"]) != 1:
        raise ValueError("Project Agent 管理服务须有唯一的启动记录")
    token = secrets.token_hex(32)
    launches = []
    for record in distribution.host["launches"]:
        if record["key"] == subject:
            settings = json.loads(record["configuration"])
            if settings.get("service_id") != subject:
                raise ValueError("Project Agent 管理服务与启动身份不符")
            settings["agent_control"] = {"path": str(path), "token": token}
            record = {**record, "configuration": json.dumps(settings)}
        launches.append(record)
    return replace(distribution, host={**distribution.host, "launches": launches}), token


async def _reply(manager: ServiceManager, token: str, payload: bytes) -> bytes:
    try:
        request = json.loads(payload)
        if (
            not isinstance(request, dict)
            or not isinstance(request.get("token"), str)
            or not request["token"].isascii()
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
    return json.dumps(response, ensure_ascii=False).encode() + b"\n"


@asynccontextmanager
async def serve_agents(
    path: Path | str, token: str, manager: ServiceManager
) -> AsyncIterator[None]:
    """在 Init 私有目录下开放受限的 Agent 控制通道。"""
    async with serve_lines(path, lambda data: _reply(manager, token, data)):
        yield
