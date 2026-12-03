"""通过 Agentconf SDK 管理 MCP 连接、认证身份及静态预览。"""

from agentconf import AgentsConfig
from agentconf.exceptions import RevisionConflictError
from agentconf.models.mcp_provider import MCPProviderCreate, MCPProviderUpdate
from agentconf.models.mcp_server import (
    GenericMCPConnection,
    MCPServer,
    MCPServerCreate,
    MCPServerUpdate,
)
from agentconf.models.secure import contains_mask, reveal
from ghrah_kernel.provider import ProviderResult

from .config_requests import changed_fields, page, read_revision, read_text
from .mcp_views import mcp_identity, mcp_provider_view, mcp_resolved_view, mcp_server_view
from .views import endpoint_name_view, restore_secrets

MCP_ACTIONS = (
    "mcp_provider_list",
    "mcp_provider_get",
    "mcp_provider_create",
    "mcp_provider_update",
    "mcp_provider_delete",
    "mcp_provider_references",
    "mcp_server_list",
    "mcp_server_get",
    "mcp_server_create",
    "mcp_server_update",
    "mcp_server_delete",
    "mcp_server_resolve",
)


def mcp_provider_fields(config: dict) -> dict:
    """在打开可写库前校验首次 MCP Provider 创建。"""
    if contains_mask(config):
        raise ValueError("新配置不能包含旧值掩码")
    fields = changed_fields(config, MCPProviderCreate)
    read_text(fields["name"])
    return fields


def _matches_revision(actual: int, expected: int) -> None:
    if actual != read_revision(expected):
        raise RevisionConflictError("配置修订已变化")


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("配置必须为对象")
    return value


def _reject_mask(value: object) -> None:
    if contains_mask(value):
        raise ValueError("新凭据不能使用旧值掩码")


def _settings_update(server: MCPServer, transport: str, patch: dict) -> dict:
    old = server.settings
    if transport != server.transport:
        stored = {}
    elif isinstance(old, GenericMCPConnection):
        stored = reveal(old.options)
    else:
        stored = reveal(old)
    if transport in {"streamable_http", "stdio"}:
        secret_maps = {"headers"} if transport == "streamable_http" else {"args", "env"}
        for field in patch.keys() - secret_maps:
            _reject_mask(patch[field])
        return {**stored, **restore_secrets(patch, stored)}
    return restore_secrets(patch, stored)


def _auth_update(server: MCPServer, patch: dict) -> dict:
    _reject_mask(patch)
    if patch.get("mode") == server.auth.mode == "external" and "reference" not in patch:
        return {**patch, "reference": reveal(server.auth.reference)}
    return patch


def _server_changes(server: MCPServer, config: dict) -> dict:
    config = _object(config)
    changes = dict(config)
    if "name" in changes and changes["name"] != server.name:
        read_text(changes["name"])
    transport = changes.get("transport", server.transport)
    if "transport" in changes:
        read_text(transport)
    if transport != server.transport or "settings" in changes:
        changes["settings"] = _settings_update(
            server, transport, _object(changes.get("settings", {}))
        )
    if "auth" in changes:
        changes["auth"] = _auth_update(server, _object(changes["auth"]))
    return changed_fields(changes, MCPServerUpdate)


class McpConfig:
    """执行 MCP 管理动作，数据库会话由 Agentconf 组件入口管理。"""

    def mcp_provider_list(self, client: AgentsConfig, *, cursor: str | None = None) -> dict:
        """按稳定 ID 分页读取认证身份。"""
        return page(client.list_mcp_providers(), cursor, lambda row: row.id, mcp_provider_view)

    def mcp_provider_get(self, client: AgentsConfig, *, id: str) -> dict:
        """打开认证身份的脱敏详情。"""
        return mcp_provider_view(client.get_mcp_provider_by_id(read_text(id)))

    def mcp_provider_create(self, client: AgentsConfig, *, config: dict) -> dict:
        """建立共享认证身份。"""
        return mcp_provider_view(client.create_mcp_provider(**mcp_provider_fields(config)))

    def mcp_provider_update(
        self, client: AgentsConfig, *, id: str, expected_revision: int, config: dict
    ) -> dict | ProviderResult:
        """按修订修改身份配置，未提供的密钥由 SDK 保留。"""
        row = client.get_mcp_provider_by_id(read_text(id))
        _matches_revision(row.revision, expected_revision)
        changes = changed_fields(config, MCPProviderUpdate)
        _reject_mask(changes)
        if "name" in changes and changes["name"] != row.name:
            read_text(changes["name"])
        if not changes:
            return ProviderResult(mcp_provider_view(row), "NO_EFFECT")
        updated = client.update_mcp_provider(
            row.name, expected_id=row.id, expected_revision=expected_revision, **changes
        )
        return mcp_provider_view(updated)

    def mcp_provider_delete(self, client: AgentsConfig, *, id: str, expected_revision: int) -> dict:
        """委托 SDK 拒绝删除被 Server 引用的身份。"""
        row = client.get_mcp_provider_by_id(read_text(id))
        client.delete_mcp_provider(
            row.name, expected_id=row.id, expected_revision=read_revision(expected_revision)
        )
        return mcp_identity(row)

    def mcp_provider_references(
        self, client: AgentsConfig, *, id: str, cursor: str | None = None
    ) -> dict:
        """按稳定 ID 列出引用该认证身份的服务。"""
        row = client.get_mcp_provider_by_id(read_text(id))
        references = client.mcp_provider_references(row.name)
        return page(
            references,
            cursor,
            lambda ref: ref["id"],
            lambda ref: {**ref, "name": endpoint_name_view(ref["name"], ref["id"])},
        )

    def mcp_server_list(
        self, client: AgentsConfig, *, cursor: str | None = None, transport: str | None = None
    ) -> dict:
        """分页读取连接摘要，可按 transport 筛选。"""
        rows = client.list_mcp_servers(transport=read_text(transport) if transport else None)
        return page(
            rows, cursor, lambda row: row.id, lambda row: mcp_server_view(row, summary=True)
        )

    def mcp_server_get(self, client: AgentsConfig, *, id: str) -> dict:
        """读取已有连接及脱敏的编辑值。"""
        return mcp_server_view(client.get_mcp_server_by_id(read_text(id)))

    def mcp_server_create(self, client: AgentsConfig, *, config: dict) -> dict:
        """通过 SDK 校验连接、transport 及认证绑定。"""
        fields = _object(config)
        _reject_mask(fields)
        MCPServerCreate.model_validate(fields)
        read_text(fields["name"])
        read_text(fields["transport"])
        return mcp_server_view(client.create_mcp_server(**fields))

    def mcp_server_update(
        self, client: AgentsConfig, *, id: str, expected_revision: int, config: dict
    ) -> dict | ProviderResult:
        """按稳定 ID 和修订更新连接，保留未修改的实际连接值。"""
        row = client.get_mcp_server_by_id(read_text(id))
        _matches_revision(row.revision, expected_revision)
        changes = _server_changes(row, config)
        if not changes:
            return ProviderResult(mcp_server_view(row), "NO_EFFECT")
        updated = client.update_mcp_server(
            row.name, expected_id=row.id, expected_revision=expected_revision, **changes
        )
        return mcp_server_view(updated)

    def mcp_server_delete(self, client: AgentsConfig, *, id: str, expected_revision: int) -> dict:
        """按 ID 和修订删除已保存的静态连接。"""
        row = client.get_mcp_server_by_id(read_text(id))
        client.delete_mcp_server(
            row.name, expected_id=row.id, expected_revision=read_revision(expected_revision)
        )
        return mcp_identity(row)

    def mcp_server_resolve(self, client: AgentsConfig, *, id: str) -> dict:
        """交付静态认证与连接预览，SDK 解析不会联系服务端。"""
        row = client.get_mcp_server_by_id(read_text(id))
        resolved = client.resolve_mcp_server(row.name)
        if resolved.server_id != row.id:
            raise RevisionConflictError("MCP 连接身份已变化")
        return mcp_resolved_view(resolved)
