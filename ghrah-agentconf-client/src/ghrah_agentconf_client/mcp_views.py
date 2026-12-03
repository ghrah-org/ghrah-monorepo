"""MCP 管理页面的静态读面，原始连接值只留在 SDK 会话内。"""

import json
from typing import Any

from agentconf.models.mcp_provider import MCPProvider
from agentconf.models.mcp_server import (
    MCPConnection,
    MCPServer,
    StdioConnection,
    StreamableHTTPConnection,
)
from agentconf.models.resolved import ResolvedMCPServer
from agentconf.models.secure import reveal

from .views import endpoint_name_view, mask_secrets, public_origin, text_view


def mcp_identity(resource: MCPProvider | MCPServer) -> dict:
    """提供稳定 ID、修订和有界名称，供列表和表单复用。"""
    name = endpoint_name_view(resource.name, resource.id)
    result = {"id": resource.id, "revision": resource.revision, "name": name}
    if name != resource.name:
        result["name_truncated"] = True
    return result


def mcp_provider_view(provider: MCPProvider) -> dict:
    """返回认证身份配置状态及不含密钥的默认绑定。"""
    vendor = text_view(provider.vendor) if provider.vendor is not None else None
    result = {
        **mcp_identity(provider),
        "vendor": vendor,
        "api_key_configured": bool(reveal(provider.api_key)),
    }
    if vendor != provider.vendor:
        result["vendor_truncated"] = True
    binding = reveal(provider.default_binding)
    oversized = len(json.dumps(binding, ensure_ascii=False).encode()) > 5000
    result["default_binding"] = None if oversized else binding
    if oversized:
        result["default_binding_truncated"] = True
    return result


def _bounded_mask(value: Any) -> Any:
    masked = mask_secrets(value)
    return masked if len(json.dumps(masked, ensure_ascii=False).encode()) <= 5000 else None


def _settings_view(settings: MCPConnection) -> dict:
    if isinstance(settings, StreamableHTTPConnection):
        return {
            "url_origin": text_view(public_origin(reveal(settings.url))),
            "headers": _bounded_mask(reveal(settings.headers)),
            "connect_timeout": settings.connect_timeout,
            "protocol_version_hint": settings.protocol_version_hint,
        }
    if isinstance(settings, StdioConnection):
        return {
            "command_configured": bool(reveal(settings.command)),
            "args": _bounded_mask(reveal(settings.args)),
            "env": _bounded_mask(reveal(settings.env)),
            "cwd_configured": bool(reveal(settings.cwd)),
            "connect_timeout": settings.connect_timeout,
        }
    return {"options": _bounded_mask(reveal(settings.options))}


def mcp_server_view(server: MCPServer, *, summary: bool = False) -> dict:
    """返回连接摘要或带掩码的编辑详情。"""
    result = {
        **mcp_identity(server),
        "transport": server.transport,
        "auth": {"mode": server.auth.mode},
    }
    if not summary:
        auth = reveal(server.auth)
        reference = auth.pop("reference", None)
        result["auth"] = {**auth, "reference_configured": bool(reference)}
        result["settings"] = _settings_view(server.settings)
    return result


def mcp_resolved_view(server: ResolvedMCPServer) -> dict:
    """呈现解析后的连接来源与认证绑定，不返回凭据。"""
    auth = reveal(server.auth)
    if auth is not None:
        auth["reference_configured"] = bool(auth.pop("reference", None))
        if auth.get("provider_name") is not None:
            auth["provider_name"] = endpoint_name_view(auth["provider_name"], auth["provider_id"])
    return {
        "id": server.server_id,
        "name": endpoint_name_view(server.name, server.server_id),
        "revision": server.revision,
        "transport": server.transport,
        "settings": _settings_view(server.connection),
        "auth": auth,
    }
