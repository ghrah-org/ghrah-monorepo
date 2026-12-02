"""从部署配置调用已安装快照声明的 MCP 成员。"""

import asyncio
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2
from ghrah.ability.package.definition import OperationDefinition
from ghrah.ability.package.sources import PackageVersion
from ghrah.ability.records import JsonValue, ToolHandler, ToolRef
from ghrah.agents.directory import AgentRun
from ghrah.core import Core
from ghrah.errors import CoreError
from jsonschema import Draft202012Validator, ValidationError

from mcp.client import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams, Tool

from .result import project_result


@dataclass(frozen=True, slots=True)
class Endpoint:
    """部署签发的 MCP 端点，密钥来自进程环境。"""

    url: str
    bearer_env: str | None = None

    def __post_init__(self) -> None:
        url = urlsplit(self.url)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.fragment
        ):
            raise ValueError("MCP 端点需要合法的 HTTP(S) 地址")

    def headers(self) -> dict[str, str]:
        """按部署指定的环境变量读取请求凭证。"""
        if self.bearer_env is None:
            return {}
        if not (secret := os.environ.get(self.bearer_env)):
            raise CoreError("TOOL_UNAVAILABLE", "MCP 部署凭证未配置")
        return {"Authorization": f"Bearer {secret}"}


class McpTools:
    """使用固定端点和工具名完成独立的 MCP 请求。"""

    def __init__(self, servers: Mapping[str, Endpoint]) -> None:
        self._servers = dict(servers)

    async def discover(self, server: str) -> list[Tool]:
        """发现部署已配置的工具，限制连接时间、页数与快照体积。"""
        endpoint = self._servers.get(server)
        if endpoint is None:
            raise CoreError("MCP_UNAVAILABLE", "MCP 服务不在 Core 部署配置中")
        try:
            async with (
                asyncio.timeout(20),
                httpx2.AsyncClient(headers=endpoint.headers(), trust_env=False) as client,
                streamable_http_client(endpoint.url, http_client=client) as streams,
                ClientSession(streams[0], streams[1]) as session,
            ):
                await session.initialize()
                tools, cursors, size = [], set(), 0
                params = None
                for _ in range(32):
                    page = await session.list_tools(params=params)
                    size += len(page.model_dump_json().encode())
                    tools.extend(page.tools)
                    if size > 2 << 20 or len(tools) > 2000:
                        raise CoreError("MCP_UNAVAILABLE", "工具目录超过安装预算")
                    if page.next_cursor is None:
                        return tools
                    if page.next_cursor in cursors:
                        break
                    cursors.add(page.next_cursor)
                    params = PaginatedRequestParams(cursor=page.next_cursor)
        except Exception as exc:
            raise CoreError("MCP_UNAVAILABLE", "无法发现已配置的 MCP 工具") from exc
        raise CoreError("MCP_UNAVAILABLE", "MCP 工具分页无效或超过预算")

    def handler(
        self, core: Core, ref: ToolRef, version: PackageVersion, operation: OperationDefinition
    ) -> ToolHandler | None:
        """关联快照中的 server/tool 与受信端点。"""
        member = operation.mcp
        if member is None or (endpoint := self._servers.get(member.server)) is None:
            return None
        validator = Draft202012Validator(operation.input_schema)

        async def invoke(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
            if not version.available():
                raise CoreError("TOOL_UNAVAILABLE", "MCP 快照已撤回或摘要已改变")
            try:
                validator.validate(arguments)
            except ValidationError as exc:
                raise CoreError("INVALID_ARGUMENT", "MCP 请求参数不符合快照定义") from exc
            sent = False
            try:
                headers = endpoint.headers()
                async with (
                    asyncio.timeout(operation.execution.timeout_ms / 1000),
                    httpx2.AsyncClient(headers=headers, trust_env=False) as client,
                    streamable_http_client(endpoint.url, http_client=client) as streams,
                    ClientSession(streams[0], streams[1]) as session,
                ):
                    await session.initialize()
                    if (
                        not version.available()
                        or core.agents.get(run.agent_id).instance_id != run.instance_id
                        or not core.abilities.explain(run.agent_id, ref).allowed
                    ):
                        raise CoreError("ABILITY_DENIED", "MCP 成员授权或实例已撤回")
                    sent = True
                    response = await session.call_tool(member.tool, arguments=arguments)
            except Exception as exc:
                if error := _contains_core_error(exc):
                    raise error from None
                if sent and not member.read_only:
                    raise CoreError("TOOL_OUTCOME_UNKNOWN", "MCP 写入效果未确认") from exc
                code = "TOOL_TIMEOUT" if isinstance(exc, TimeoutError) else "TOOL_FAILED"
                raise CoreError(code, "MCP 请求未完成") from exc
            outcome = project_result(response)
            if outcome.is_error:
                raise CoreError("TOOL_FAILED", "MCP 服务报告工具执行失败")
            return {"content": outcome.render_for_model()}

        return invoke


def _contains_core_error(error: BaseException) -> CoreError | None:
    if isinstance(error, CoreError):
        return error
    if isinstance(error, BaseExceptionGroup):
        for member in error.exceptions:
            if result := _contains_core_error(member):
                return result
    return None
