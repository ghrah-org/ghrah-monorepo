"""从发行版配置建立 Core 的 MCP 端口。"""

from pathlib import Path

from agentconf import AgentsConfig
from ghrah.mcp.runtime import Endpoint, McpTools
from ghrah.validation import identifier

from .mcp_agentconf import AgentconfMcpSource


def _mapping(config: dict, key: str) -> dict:
    values = config.get(key, {})
    if not isinstance(values, dict):
        raise ValueError(f"{key} 必须是配置表")
    return values


def mcp_tools(config: dict) -> McpTools:
    """读取部署设置并装配 MCP 执行端口。"""
    servers = {}
    for name, entry in _mapping(config, "mcp_servers").items():
        identifier(name, "MCP server")
        if (
            not isinstance(entry, dict)
            or not entry.keys() <= {"url", "bearer_env"}
            or not isinstance(entry.get("url"), str)
            or ("bearer_env" in entry and not isinstance(entry["bearer_env"], str))
        ):
            raise ValueError("MCP 服务器须包含 url 和可选 bearer_env")
        servers[name] = Endpoint(entry["url"], entry.get("bearer_env"))

    database = config.get("agentconf_db_path")
    if database is not None and (not isinstance(database, str) or not database.strip()):
        raise ValueError("agentconf_db_path 必须是非空路径")
    agentconf_mcp = config.get("agentconf_mcp", database is not None)
    if type(agentconf_mcp) is not bool:
        raise ValueError("agentconf_mcp 必须是布尔值")
    source = (
        AgentconfMcpSource(Path(database or AgentsConfig.DEFAULT_DB_PATH).expanduser().resolve())
        if agentconf_mcp
        else None
    )

    return McpTools(servers, source.resolve if source else None)
