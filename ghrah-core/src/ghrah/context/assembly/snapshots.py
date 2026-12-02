"""从 Agent 的当前运行环境读取并渲染模型请求快照。"""

from typing import Any

from .spec import AssemblyContext, InjectionPayload, InjectionSpec


def _render_cluster_context_section(cluster_context: dict[str, Any]) -> str:
    """渲染 [Cluster Context] prompt 注入段。

    形状（截断上限已在 SupervisorActor.get_cluster_context 侧落实）：
        [Cluster Context]
        members:
        - name: <name> | description: <desc> | tags: [a, b]

    Args:
        cluster_context: ``supervisor.get_cluster_context()`` 的返回

    Returns:
        渲染后的 prompt 段（不含尾随空行，由拼接方决定间距）
    """
    members = cluster_context.get("members", [])
    lines = ["[Cluster Context]"]
    if members:
        lines.append("members:")
        for m in members:
            tags = ", ".join(m.get("tags", []))
            tag_part = f" | tags: [{tags}]" if tags else ""
            lines.append(
                f"- name: {m.get('name', '')} | description: {m.get('description', '')}{tag_part}"
            )
    else:
        lines.append("members: (empty)")
    return "\n".join(lines)


def _render_environment_section(environment_info: dict[str, Any]) -> str:
    """渲染 [Environment] prompt 注入段（授权边界可查询，008 T-2）。

    形状（由 CoreUnit spawn 流程组装快照）：
        [Environment]
        deployment: subject-mounted
        workspace_root: /path/to/ws
        allowed_roots:
        - /path/to/ws
        hitl_timeout: 300s
        hitl_consecutive_timeout_limit: 0 (disabled)

    Args:
        environment_info: 环境快照 dict

    Returns:
        渲染后的 prompt 段（不含尾随空行，由拼接方决定间距）
    """
    lines = ["[Environment]"]
    deployment = environment_info.get("deployment", "")
    lines.append(f"deployment: {deployment or 'standalone'}")
    for key in ("workspace_root", "default_working_dir"):
        value = environment_info.get(key)
        if value:
            lines.append(f"{key}: {value}")
    roots = environment_info.get("allowed_roots") or []
    if roots:
        lines.append("allowed_roots:")
        lines.extend(f"- {root}" for root in roots)
    hitl_timeout = environment_info.get("hitl_timeout")
    if hitl_timeout is not None:
        lines.append(f"hitl_timeout: {hitl_timeout}s")
    limit = environment_info.get("hitl_consecutive_timeout_limit")
    if limit:
        lines.append(f"hitl_consecutive_timeout_limit: {limit}")
        lines.append(f"hitl_degraded_timeout: {environment_info.get('hitl_degraded_timeout')}s")
    return "\n".join(lines)


async def provide_environment(ctx: AssemblyContext) -> InjectionPayload | None:
    """读取本次环境快照，复用原有说明格式。"""
    info = ctx.read_environment() if ctx.read_environment is not None else None
    return InjectionPayload(_render_environment_section(info)) if info else None


async def provide_cluster_members(ctx: AssemblyContext) -> InjectionPayload | None:
    """读取集群当前注册的成员，复用原有说明格式。"""
    if ctx.read_cluster_context is None:
        return None
    return InjectionPayload(_render_cluster_context_section(ctx.read_cluster_context()))


ENVIRONMENT = InjectionSpec(name="environment", order=100, provider=provide_environment)
CLUSTER_MEMBERS = InjectionSpec(name="cluster-members", order=150, provider=provide_cluster_members)
