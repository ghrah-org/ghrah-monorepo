"""从发行版配置建立 Core 的 MCP 端口。"""

from pathlib import Path

from agentconf import AgentsConfig
from ghrah.ability_management.mcp_agentconf import AgentconfMcpSource
from ghrah.legacy.ability.execution.trust import (
    ExecutablePin,
    ScriptPin,
)
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.mcp.runtime import (
    Endpoint,
    McpTools,
)
from ghrah.legacy.validation import (
    identifier,
    text_value,
)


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

    readonly = {}
    for name, tools in _mapping(config, "mcp_readonly").items():
        text_value(name, "MCP 服务器名称", max_length=256)
        if not isinstance(tools, list) or not all(
            isinstance(tool, str) and 0 < len(tool) <= 256 for tool in tools
        ):
            raise ValueError("MCP 只读许可需要远端工具名列表")
        readonly[name] = frozenset(tools)
    return McpTools(servers, source.resolve if source else None, readonly)


def execution_pins(config: dict) -> tuple[frozenset[ExecutablePin], frozenset[ScriptPin]]:
    """从受信发行版配置读取本地 Operation 与 Skill 脚本的独立许可。"""
    table = _mapping(config, "execution_trust")
    if table.keys() - {"python_readonly", "skill_scripts"}:
        raise ValueError("执行许可包含未知配置")

    def entries(key: str, *, script: bool) -> list[dict]:
        rows = table.get(key, [])
        fields = {"package", "version", "member", "digest"}
        if script:
            fields.add("script")
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and row.keys() == fields for row in rows
        ):
            raise ValueError("执行许可需要精确成员、摘要及所需的脚本键")
        return rows

    def pin(row: dict) -> ExecutablePin:
        return ExecutablePin(ToolRef(row["package"], row["version"], row["member"]), row["digest"])

    return (
        frozenset(pin(row) for row in entries("python_readonly", script=False)),
        frozenset(
            ScriptPin(pin(row), row["script"]) for row in entries("skill_scripts", script=True)
        ),
    )
