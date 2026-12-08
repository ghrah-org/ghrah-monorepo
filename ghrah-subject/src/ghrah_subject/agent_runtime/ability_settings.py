"""从发行版配置建立独立 Core 的文件权限和 MCP 端口。"""

from pathlib import Path

from agentconf import AgentsConfig
from ghrah.ability.builtin.fs_tools import FilesystemScope, FilesystemTools
from ghrah.agents.directory import AgentRun
from ghrah.errors import CoreError
from ghrah.mcp.runtime import Endpoint, McpTools
from ghrah.validation import identifier
from ghrah_kernel.kernel_client import KernelClient

from .mcp_agentconf import AgentconfMcpSource
from .workspace import WorkspaceClient, call_provider


def _mapping(config: dict, key: str) -> dict:
    values = config.get(key, {})
    if not isinstance(values, dict):
        raise ValueError(f"{key} 必须是配置表")
    return values


def ability_ports(
    config: dict, caller: KernelClient, workspace: WorkspaceClient | None = None
) -> tuple[FilesystemTools, McpTools]:
    """读取部署设置并装配可选的受信审批 Scheme。"""
    scopes = {}
    for agent, entry in _mapping(config, "filesystem_scopes").items():
        identifier(agent, "Agent 标识")
        if (
            not isinstance(entry, dict)
            or not entry.keys() <= {"root", "writable"}
            or not isinstance(entry.get("root"), str)
            or type(entry.get("writable", False)) is not bool
        ):
            raise ValueError("文件范围须包含 root 和可选 writable")
        scopes[agent] = FilesystemScope(Path(entry["root"]), entry.get("writable", False))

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

    approval = config.get("filesystem_approval")
    if approval is not None and (not isinstance(approval, str) or not approval.startswith("/")):
        raise ValueError("filesystem_approval 必须是绝对 Scheme 路径")
    room_write = config.get("workspace_write_approval", False)
    if type(room_write) is not bool or (room_write and workspace is None):
        raise ValueError("workspace_write_approval 必须是布尔值，启用时需要 workspace_mount")

    async def approve(run: AgentRun, operation: str, paths: tuple[str, ...]) -> bool:
        payload = {
            "agent_id": run.agent_id,
            "instance_id": run.instance_id,
            "operation": operation,
            "paths": list(paths),
        }
        try:
            reply = await call_provider(
                caller, approval, "approve_filesystem", payload, timeout_ms=55_000
            )
        except CoreError as exc:
            raise CoreError("PROVIDER_UNAVAILABLE", "文件审批服务不可用") from exc
        return reply.get("approved") is True

    return (
        FilesystemTools(
            scopes,
            approve if approval else None,
            workspace=workspace.file_scope if workspace else None,
            workspace_active=workspace.active if workspace else None,
            write_planner=workspace.file_write_plan if room_write and workspace else None,
            managed_write=workspace.file_write_execute if room_write and workspace else None,
        ),
        McpTools(servers, source.resolve if source else None),
    )
