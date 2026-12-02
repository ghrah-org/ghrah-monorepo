"""从发行版配置建立独立 Core 的文件权限和 MCP 端口。"""

from pathlib import Path

from ghrah_core.ability.builtin.fs_tools import FilesystemScope, FilesystemTools
from ghrah_core.agents.directory import AgentRun
from ghrah_core.errors import CoreError
from ghrah_core.mcp.runtime import Endpoint, McpTools
from ghrah_core.validation import identifier
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient


def _mapping(config: dict, key: str) -> dict:
    values = config.get(key, {})
    if not isinstance(values, dict):
        raise ValueError(f"{key} 必须是配置表")
    return values


def ability_ports(config: dict, caller: KernelClient) -> tuple[FilesystemTools, McpTools]:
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

    approval = config.get("filesystem_approval")
    if approval is not None and (not isinstance(approval, str) or not approval.startswith("/")):
        raise ValueError("filesystem_approval 必须是绝对 Scheme 路径")

    async def approve(run: AgentRun, operation: str, paths: tuple[str, ...]) -> bool:
        payload = {
            "agent_id": run.agent_id,
            "instance_id": run.instance_id,
            "operation": operation,
            "paths": list(paths),
        }
        try:
            handle = await caller.open(approval, actions=["approve_filesystem"])
            try:
                invocation = await caller.invoke(
                    handle, "approve_filesystem", payload, timeout_ms=55_000
                )
                try:
                    reply = await caller.wait(invocation, timeout_ms=56_000)
                finally:
                    await caller.close(invocation)
            finally:
                await caller.close(handle)
        except (RemoteError, OSError) as exc:
            raise CoreError("PROVIDER_UNAVAILABLE", "文件审批服务不可用") from exc
        if reply.error or reply.delivery_status != "DELIVERED":
            raise CoreError("PROVIDER_UNAVAILABLE", "文件审批结果不可用")
        return isinstance(reply.value, dict) and reply.value.get("approved") is True

    return FilesystemTools(scopes, approve if approval else None), McpTools(servers)
