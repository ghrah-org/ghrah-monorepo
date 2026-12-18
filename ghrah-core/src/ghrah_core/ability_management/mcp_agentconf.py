"""在受信 Core 宿主中按固定的 Agentconf 修订读取 MCP 连接。"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from agentconf import AgentsConfig
from agentconf.exceptions import (
    AgentsConfigError,
    MCPCredentialMissingError,
    MCPProviderNotFoundError,
    MCPServerNotFoundError,
    MigrationRequiredError,
    RevisionConflictError,
)
from agentconf.models.mcp_provider import AUTH_PLACEHOLDER
from agentconf.models.mcp_server import StreamableHTTPConnection
from agentconf.models.resolved import ResolvedMCPServer

from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.mcp.runtime import HttpConnection

type Identity = tuple[str, int, str | None, int | None]


def _identity(record: ResolvedMCPServer) -> Identity:
    auth = record.auth
    if auth is None:
        raise CoreError("MCP_UNAVAILABLE", "Agentconf MCP 服务缺少认证配置")
    return record.server_id, record.revision, auth.provider_id, auth.provider_revision


def _changed() -> CoreError:
    return CoreError("MCP_CONFIG_CHANGED", "MCP 连接或凭据已变化，请重新装配 Core 能力目录")


@dataclass(frozen=True, slots=True)
class AgentconfSnapshot:
    """固定 Server 与 Provider 的稳定 ID 和修订，连接值留在 Agentconf。"""

    database: Path
    name: str
    identity: Identity

    def connect(self) -> HttpConnection:
        """获准发现或调用后读取同一修订的连接和凭据。"""
        try:
            with AgentsConfig(self.database, read_only=True) as client:
                record = client.resolve_mcp_server(self.name)
                if _identity(record) != self.identity:
                    raise _changed()
                auth, connection = record.auth, record.connection
                assert auth is not None and isinstance(connection, StreamableHTTPConnection)
                headers = dict(connection.headers.get_secret_value())
                if auth.mode == "inline":
                    headers = dict(
                        client.read_mcp_inline_headers(
                            record.server_id, expected_server_revision=record.revision
                        ).get_secret_value()
                    )
                elif auth.mode == "provider":
                    assert auth.binding is not None
                    key = client.read_mcp_credential(
                        record.server_id,
                        expected_server_revision=record.revision,
                        expected_provider_id=auth.provider_id,
                        expected_provider_revision=auth.provider_revision,
                    )
                    headers[auth.binding.name] = auth.binding.value_template.replace(
                        AUTH_PLACEHOLDER, key.get_secret_value()
                    )
                return HttpConnection(
                    connection.url.get_secret_value(), headers, connection.connect_timeout
                )
        except RevisionConflictError, MCPServerNotFoundError, MCPProviderNotFoundError:
            raise _changed() from None
        except MCPCredentialMissingError:
            raise CoreError("MCP_UNAVAILABLE", "MCP 共享认证尚未配置密钥") from None
        except CoreError:
            raise
        except AgentsConfigError, sqlite3.Error, OSError, ValueError:
            raise CoreError("MCP_UNAVAILABLE", "Agentconf MCP 连接或认证配置不可用") from None


@dataclass(frozen=True, slots=True)
class AgentconfMcpSource:
    """通过只读 SDK 解析发行版配置库中的具名 MCP 服务。"""

    database: Path

    def resolve(self, name: str) -> AgentconfSnapshot:
        """解析连接身份并检查当前宿主是否支持传输与认证方式。"""
        try:
            with AgentsConfig(self.database, read_only=True) as client:
                record = client.resolve_mcp_server(name)
                identity = _identity(record)
        except MCPServerNotFoundError:
            raise CoreError("MCP_UNAVAILABLE", "Agentconf 中没有该 MCP 服务") from None
        except MigrationRequiredError:
            raise CoreError("MCP_UNAVAILABLE", "Agentconf 配置库需要显式迁移") from None
        except CoreError:
            raise
        except AgentsConfigError, sqlite3.Error, OSError, ValueError:
            raise CoreError("MCP_UNAVAILABLE", "无法读取 Agentconf MCP 配置") from None
        if not isinstance(record.connection, StreamableHTTPConnection):
            raise CoreError("MCP_UNSUPPORTED_TRANSPORT", "Core 仅支持 Streamable HTTP MCP 服务")
        if record.auth is not None and record.auth.mode == "external":
            raise CoreError("MCP_UNSUPPORTED_AUTH", "Core 尚未接入 MCP 外部凭据")
        return AgentconfSnapshot(self.database, name, identity)
