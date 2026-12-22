"""从部署配置调用已安装快照声明的 MCP 成员。"""

import asyncio
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

import httpx2
from ghrah.legacy.ability.execution.invocation import HostInvocation, SdkInvocation, SourceTool
from ghrah.legacy.ability.package.definition import OperationDefinition
from ghrah.legacy.ability.package.sources import PackageVersion
from ghrah.legacy.ability.records import JsonValue, ToolRef
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from jsonschema import Draft202012Validator, ValidationError
from mcp.client import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams, Tool
from referencing import Registry

from .result import project_result


def _validate_url(value: str) -> None:
    url = urlsplit(value)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.fragment
    ):
        raise ValueError("MCP 端点需要合法的 HTTP(S) 地址")
    _ = url.port


@dataclass(frozen=True, slots=True)
class HttpConnection:
    """本次请求实际使用的地址和请求头，只在调用期间持有。"""

    url: str = field(repr=False)
    headers: dict[str, str] = field(repr=False)
    connect_timeout: float | None = None

    def __post_init__(self) -> None:
        _validate_url(self.url)

    def client(self) -> httpx2.AsyncClient:
        """建立忽略代理环境的 MCP HTTP 客户端。"""
        if self.connect_timeout is None:
            return httpx2.AsyncClient(headers=self.headers, trust_env=False)
        timeout = httpx2.Timeout(5.0, connect=self.connect_timeout)
        return httpx2.AsyncClient(headers=self.headers, trust_env=False, timeout=timeout)


class ConnectionSnapshot(Protocol):
    """从已固定的配置版本读取供本次 HTTP 请求使用的值。"""

    def connect(self) -> HttpConnection:
        """核对固定配置，读取实际连接参数。"""
        ...


@dataclass(frozen=True, slots=True)
class Endpoint:
    """部署签发的 MCP 端点，密钥来自进程环境。"""

    url: str
    bearer_env: str | None = None

    def __post_init__(self) -> None:
        _validate_url(self.url)

    def headers(self) -> dict[str, str]:
        """按部署指定的环境变量读取请求凭证。"""
        if self.bearer_env is None:
            return {}
        if not (secret := os.environ.get(self.bearer_env)):
            raise CoreError("TOOL_UNAVAILABLE", "MCP 部署凭证未配置")
        return {"Authorization": f"Bearer {secret}"}

    def connect(self) -> HttpConnection:
        """读取静态部署指定的连接凭据。"""
        return HttpConnection(self.url, self.headers())


class McpTools:
    """使用固定端点和工具名完成独立的 MCP 请求。"""

    def __init__(
        self,
        servers: Mapping[str, Endpoint],
        source: Callable[[str], ConnectionSnapshot] | None = None,
        readonly: Mapping[str, frozenset[str]] | None = None,
    ) -> None:
        self._servers = dict(servers)
        self._source = source
        self._readonly = dict(readonly or {})
        self._snapshots: dict[str, ConnectionSnapshot] = {}

    def reconfigure(self, reload: Callable[[], bool]) -> bool:
        """显式刷新安装目录时重新固定连接，失败时保留此前已固定的连接版本。"""
        previous = self._snapshots
        self._snapshots = {}
        try:
            changed = reload()
        except BaseException:
            self._snapshots = previous
            raise
        return changed or self._snapshots != previous

    def _snapshot(self, server: str) -> ConnectionSnapshot:
        if endpoint := self._servers.get(server):
            return endpoint
        if self._source is None:
            raise CoreError("MCP_UNAVAILABLE", "MCP 服务不在 Core 部署配置中")
        if server not in self._snapshots:
            self._snapshots[server] = self._source(server)
        return self._snapshots[server]

    async def discover(self, server: str) -> list[Tool]:
        """发现部署已配置的工具，限制连接时间、页数与快照体积。"""
        endpoint = self._snapshot(server)
        try:
            connection = await asyncio.to_thread(endpoint.connect)
            async with (
                asyncio.timeout(20),
                connection.client() as client,
                streamable_http_client(connection.url, http_client=client) as streams,
                ClientSession(streams[0], streams[1]) as session,
            ):
                await session.initialize()
                return await _list_tools(session)
        except CoreError as exc:
            if exc.code != "TOOL_UNAVAILABLE":
                raise
            raise CoreError("MCP_UNAVAILABLE", "无法发现已配置的 MCP 工具") from None
        except Exception:
            raise CoreError("MCP_UNAVAILABLE", "无法发现已配置的 MCP 工具") from None

    def permits(self, operation: OperationDefinition) -> bool:
        """只接纳部署批准的只读服务器成员。"""
        member = operation.mcp
        return (
            member is not None
            and member.read_only
            and not set(operation.effects) - {"net:request"}
            and not operation.resources.get("paths")
            and not any(
                value for key, value in operation.permissions.items() if key != "net_access"
            )
            and member.tool in self._readonly.get(member.server, ())
        )

    def bind(
        self, core: Core, ref: ToolRef, version: PackageVersion, operation: OperationDefinition
    ) -> tuple[ConnectionSnapshot, SourceTool] | None:
        """把只读快照与受信端点绑定，返回调用所用的同一份连接修订。"""
        member = operation.mcp
        if member is None or not self.permits(operation):
            return None
        try:
            endpoint = self._snapshot(member.server)
        except CoreError:
            return None
        registry = Registry()
        validator = Draft202012Validator(operation.input_schema, registry=registry)
        output = Draft202012Validator(operation.output_schema, registry=registry)

        def require_access(run: AgentRun) -> None:
            if not version.available():
                raise CoreError("TOOL_UNAVAILABLE", "MCP 快照已撤回或摘要已改变")
            if (
                core.agents.get(run.agent_id).instance_id != run.instance_id
                or not core.abilities.explain(run.agent_id, ref).allowed
            ):
                raise CoreError("ABILITY_DENIED", "MCP 成员授权或实例已撤回")

        async def invoke(
            run: AgentRun,
            arguments: dict[str, JsonValue],
            invocation: HostInvocation | SdkInvocation,
        ) -> JsonValue:
            require_access(run)
            try:
                validator.validate(arguments)
            except ValidationError as exc:
                raise CoreError("INVALID_ARGUMENT", "MCP 请求参数不符合快照定义") from exc
            try:
                connection = await asyncio.to_thread(endpoint.connect)
                require_access(run)
                async with (
                    asyncio.timeout(operation.execution.timeout_ms / 1000),
                    connection.client() as client,
                    streamable_http_client(connection.url, http_client=client) as streams,
                    ClientSession(streams[0], streams[1]) as session,
                ):
                    await session.initialize()
                    tools = [
                        item for item in await _list_tools(session) if item.name == member.tool
                    ]
                    if (
                        len(tools) != 1
                        or not (tools[0].annotations and tools[0].annotations.read_only_hint)
                        or tools[0].input_schema != operation.input_schema
                        or (tools[0].output_schema or {}) != operation.output_schema
                    ):
                        raise CoreError("MCP_DEFINITION_CHANGED", "远端工具契约与已安装快照不符")
                    if await asyncio.to_thread(endpoint.connect) != connection:
                        raise CoreError("MCP_CONFIG_CHANGED", "MCP 连接或凭据已变化")
                    require_access(run)
                    invocation.authorize()
                    response = await session.call_tool(member.tool, arguments=arguments)
            except Exception as exc:
                if error := _contains_core_error(exc):
                    raise error from None
                code = "TOOL_TIMEOUT" if isinstance(exc, TimeoutError) else "TOOL_FAILED"
                raise CoreError(code, "MCP 请求未完成") from None
            outcome = project_result(response)
            if outcome.is_error:
                raise CoreError("TOOL_FAILED", "MCP 服务报告工具执行失败")
            if operation.output_schema:
                if outcome.structured is None or not output.is_valid(outcome.structured):
                    raise CoreError("INVALID_TOOL_OUTPUT", "MCP 结果不符合已安装契约")
                return dict(outcome.structured)
            return {"content": outcome.render_for_model()}

        return endpoint, invoke


async def _list_tools(session: ClientSession) -> list[Tool]:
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
    raise CoreError("MCP_UNAVAILABLE", "MCP 工具分页无效或超过预算")


def _contains_core_error(error: BaseException) -> CoreError | None:
    if isinstance(error, CoreError):
        return error
    if isinstance(error, BaseExceptionGroup):
        for member in error.exceptions:
            if result := _contains_core_error(member):
                return result
    return None
