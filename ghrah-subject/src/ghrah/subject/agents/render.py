# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""模板 → ``AgentAssemblySpec`` 的渲染器（纯函数，无 IO）。

这是「模板只做创建时填充」的唯一翻译点。输入是模板的**申请**与已授予事实，
输出是端口装配输入 + 待写入的授权计划 + 检查报告。

三条口径来自现有代码，不靠猜：

1. **成员全名 = ``<package>.<key>``**，内核件也逐个列成员，不按包整体。每个成员带
   ``type``（operation / skill / mcp）、``version``（能力件才有）与 ``ability_type``
   （kernel / external，仅来源标记，装载逻辑不分叉）。
2. **技能与操作一样进 ``members[]``**：模板里选了哪个技能就下发哪个，Core 侧据此
   按成员授予。技能在授权账本里的地址仍是 ``skill/<key>``（由 Core 折算），
   但装配输入只认成员全名，不再用 ``axes`` 地址代替成员。
3. **未授予的申请不静默丢弃**：留在报告的 ``not_granted`` / ``missing_packages``
   里，供检查面展示；这正是「模板申请 vs 当前授权」的差异。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from ghrah.protocol.views.core import (
    AGENT_CONTROL_MEMBER_KEYS,
    AgentAssemblyConfig,
    AgentAssemblyContext,
    AgentAssemblyLimits,
    AgentAssemblyMember,
    AgentAssemblyModel,
    AgentAssemblyPermission,
    AgentAssemblyPrompt,
    AgentAssemblySpec,
    AgentMemberAxes,
    AgentMemberPermissions,
)

from ghrah.subject.template_store.models import (
    AgentTemplateConfig,
    AgentTemplateMember,
    AgentTemplatePathRequest,
)

__all__ = [
    "GrantedPackage",
    "GrantPlan",
    "RenderError",
    "RenderReport",
    "RenderedAssembly",
    "render_assembly",
]


def _assembly_member_type(package: str, member: AgentTemplateMember) -> str:
    """模板成员类型归一：``mcp`` 命名空间的成员一律是 MCP，兼容旧模板误存 operation。"""
    if package == "mcp" or member.member.startswith("mcp."):
        return "mcp"
    return member.type


class RenderError(ValueError):
    """模板还不足以创建 Agent（缺模型、空提示词、workspace 角色解析不到）。

    ``code`` 是稳定的领域码，供 REST 映射：``assembly_not_ready`` /
    ``missing_workspace`` / ``invalid_path`` / ``invalid_binding``。
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class GrantedPackage:
    """一个已授予包的事实；由调用方从端口的能力视图读出，渲染器不自己查。"""

    package: str
    alias: str
    instance_id: str
    operations: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    scripts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class GrantPlan:
    """一次待写入的授权事实（调用方转成 ``GrantAbilityRequest``）。

    ``operations``/``skills``/``scripts`` 是授予集合；``axes`` 是各成员的
    可见/可用显式事实（地址写法见模块 docstring）；``allowed_roots`` 是硬沙盒根。
    """

    package: str
    alias: str
    instance_id: str
    operations: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    scripts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    axes: Mapping[str, tuple[bool, bool]] = field(default_factory=dict)
    allowed_roots: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderReport:
    """渲染时的差异清单；不影响 ``spec`` 的合法性，供检查面展示。

    这里**不判定外部根**：v3 的路径申请用 ``workspace_role + subpath`` 表达，
    解析结果必然落在已登记 workspace 内；「绝对根落在所有 workspace 之外」只出现
    在旧 Manifest 的导入路径上（迁移脚本负责 ``requires_path_review``）。
    """

    missing_packages: tuple[str, ...] = ()
    not_granted: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderedAssembly:
    """渲染结果：装配输入 + 授权计划 + 报告。"""

    spec: AgentAssemblySpec
    grants: tuple[GrantPlan, ...]
    report: RenderReport


def _resolve_roots(
    requests: list[AgentTemplatePathRequest],
    workspaces: Mapping[str, str],
) -> list[tuple[AgentTemplatePathRequest, str]]:
    """把 ``workspace_role + subpath`` 解析成绝对根；任何一条失败即 fail-closed。"""
    resolved: list[tuple[AgentTemplatePathRequest, str]] = []
    for item in requests:
        root = workspaces.get(item.workspace_role)
        if root is None:
            raise RenderError("missing_workspace", item.workspace_role)
        base = root.rstrip("/\\")
        subpath = item.subpath.strip()
        if subpath in {"", "."}:
            absolute = base
        else:
            if subpath.startswith(("/", "\\")) or ".." in subpath.split("/"):
                raise RenderError("invalid_path", f"{item.workspace_role}:{item.subpath}")
            absolute = f"{base}/{subpath.strip('/')}"
        resolved.append((item, absolute))
    return resolved


def _applicable(
    requests: list[tuple[AgentTemplatePathRequest, str]],
    *,
    package: str,
) -> list[tuple[AgentTemplatePathRequest, str]]:
    """挑出作用于该包成员的路径申请（agent 级对所有包生效）。"""
    return [
        (item, root) for item, root in requests if item.scope == "agent" or item.package == package
    ]


def _member_permissions(
    requests: list[tuple[AgentTemplatePathRequest, str]],
    *,
    package: str,
) -> AgentMemberPermissions | None:
    """把一个成员的路径申请折成 L2 权限；无申请时返回 ``None``（沿用包声明）。"""
    applicable = _applicable(requests, package=package)
    if not applicable:
        return None
    allowed = [root for item, root in applicable if not item.deny]
    denied = [root for item, root in applicable if item.deny]
    writes = any(not item.deny and item.access == "write" for item, _ in applicable)
    return AgentMemberPermissions(
        allowed_paths=allowed or None,
        denied_paths=denied or None,
        fs_write=True if writes else None,
    )


def _package_axes(
    requested_operations: list[tuple[str, bool, bool]],
    requested_skills: list[tuple[str, bool, list[tuple[str, bool, bool]]]],
) -> dict[str, tuple[bool, bool]]:
    """把申请的可见/可用折成 axes 地址表；脚本的 ``exec`` 进入 available。"""
    axes: dict[str, tuple[bool, bool]] = {}
    for key, visible, available in requested_operations:
        axes[f"operations/{key}"] = (visible, available)
    for key, visible, scripts in requested_skills:
        axes[f"skill/{key}"] = (visible, visible)
        for script, script_visible, script_exec in scripts:
            axes[f"skill/{key}/scripts/{script}"] = (script_visible, script_exec)
    return axes


def _config(template: AgentTemplateConfig) -> AgentAssemblyConfig:
    """模板五组 → 装配输入的 config 段。"""
    if not template.model.endpoint_name:
        raise RenderError("assembly_not_ready", "model.endpoint_name is required")
    prompt = template.prompt.system_prompt
    if not prompt.strip():
        raise RenderError("assembly_not_ready", "prompt.system_prompt is empty")
    policy = template.context_policy
    persistence = policy.overrides.persistence if policy.overrides is not None else None
    context = None
    current_time_at = policy.overrides.current_time_at if policy.overrides else None
    include_turn_number = policy.overrides.include_turn_number if policy.overrides else False
    if (
        policy.window is not None
        or persistence is not None
        or current_time_at
        or include_turn_number
    ):
        context = AgentAssemblyContext(
            window=policy.window,
            current_time_at=current_time_at,
            include_turn_number=include_turn_number,
            persistence=(
                {
                    "type": persistence.type,
                    "compress": persistence.compress,
                    "auto_persist": persistence.auto_persist,
                }
                if persistence is not None
                else None
            ),
        )
    request = template.permission_request
    return AgentAssemblyConfig(
        description=template.metadata.description,
        model=AgentAssemblyModel(
            endpoint_name=template.model.endpoint_name,
            model_overrides=template.model.model_overrides,
        ),
        prompt=AgentAssemblyPrompt(system_prompt=prompt),
        limits=AgentAssemblyLimits(
            max_iterations=policy.max_iterations,
            communication_timeout=policy.communication_timeout,
        ),
        context=context,
        surface=None,
        mcp_refs=[],
        permission=AgentAssemblyPermission(
            auto_approve=list(request.auto_approve),
            require_approval_by_default=request.require_approval_by_default,
            safe_extra_commands=list(request.safe_extra_commands),
            safe_extra_sub_commands=request.safe_extra_sub_commands,
        ),
    )


def render_assembly(
    template: AgentTemplateConfig,
    *,
    agent_name: str,
    workspaces: Mapping[str, str],
    granted: list[GrantedPackage] | None,
    initial_bindings: tuple[str, ...] | None = None,
) -> RenderedAssembly:
    """把模板渲染成装配输入 + 授权计划。

    Args:
        template: 指定 revision 的模板**配置快照**（不含 ``template_id``/``revision``/
            时间戳；那些是行与列的职责，不参与渲染）。
        agent_name: 项目内唯一的实例名（不是模板名）。
        workspaces: ``workspace_role`` → 绝对根；缺失即 ``missing_workspace``。
        granted: 该项目当前的已授予包事实（来自端口能力视图）。
        initial_bindings: 创建时选中的成员全名；只有这些成员启动后绑定进模型
            上下文。``None`` 表示按模板成员的默认轴（全部绑定）。

    Returns:
        装配输入、逐包授权计划与差异报告。

    Raises:
        RenderError: 模板尚不足以创建（``assembly_not_ready``）、workspace 角色
            解析不到（``missing_workspace``），或路径非法（``invalid_path``）。
    """
    bindings = None if initial_bindings is None else set(initial_bindings)
    config = _config(template)
    resolved_paths = _resolve_roots(list(template.path_request), workspaces)

    # ``granted=None`` 表示调用方没有授权视图（例如 Subject 直接调 Core 创建，
    # 授权由 Core 侧强制）：此时不裁剪成员，也不把任何包判成未授予。
    granted_by_name: dict[str, GrantedPackage] = (
        {} if granted is None else {item.package: item for item in granted}
    )
    members: list[AgentAssemblyMember] = []
    grants: list[GrantPlan] = []
    missing: list[str] = []
    not_granted: list[str] = []

    grouped: dict[str, list[AgentTemplateMember]] = {}
    for item in template.available_members:
        grouped.setdefault(item.package, []).append(item)

    for package, items in sorted(grouped.items()):
        first = items[0]
        # 来源标记：内核件随源码发布、没有版本层；能力件装在 <ns>/<name>/<version>/。
        # 这里只做标记，装载逻辑对两者是同一套（版本另取）。
        ability_type = first.ability_type
        version = first.version
        operations = [item for item in items if item.type != "skill"]
        skills = [item for item in items if item.type == "skill"]
        if granted is None:
            # 无授权视图：按模板申请原样装配（成员已逐个展开，不再有整包）。
            fact = None
            selected_ops = [item.key for item in operations]
            requested_ops = [(item.key, True, True) for item in operations]
        else:
            fact = granted_by_name.get(package)
            if fact is None:
                missing.append(package)
                continue
            granted_ops = set(fact.operations)
            requested_ops = [(item.key, True, True) for item in operations]
            selected_ops = []
            for key, _, _ in requested_ops:
                if key in granted_ops:
                    selected_ops.append(key)
                else:
                    not_granted.append(f"{package}.{key}")
        # 技能与脚本不进 members[]，只进授权行的 axes。
        requested_skills = [(item.key, True, []) for item in skills]
        axes = _package_axes(requested_ops, requested_skills)
        applicable = _applicable(resolved_paths, package=package)
        allowed_roots = tuple(dict.fromkeys(root for item, root in applicable if not item.deny))
        permissions = _member_permissions(resolved_paths, package=package)
        by_key = {item.key: item for item in operations}
        for key in selected_ops:
            member = by_key[key]
            visible, bind = axes.get(f"operations/{key}", (True, True))
            if bindings is not None:
                control = package == "ghrah.core" and key in AGENT_CONTROL_MEMBER_KEYS
                bind = control or member.member in bindings
                # 初始绑定同时收口到授权轴：否则 GrantPlan 仍按 (True, True) 绑定，
                # 与成员的 available 轴不一致，工具面会把未选成员也绑上。
                axes[f"operations/{key}"] = (visible, bind)
            members.append(
                AgentAssemblyMember(
                    member=member.member,
                    type=_assembly_member_type(package, member),
                    version=version,
                    ability_type=ability_type,
                    permissions=permissions,
                    axes=AgentMemberAxes(visible=visible, available=bind),
                )
            )
        # 技能按成员级下发：用户选了哪个技能，模板存了哪个，这里就传哪个。
        # 有授权视图时按授予事实过滤，和 operation 同一口径。
        granted_skills = None if granted is None else set(fact.skills)  # type: ignore[union-attr]
        for member in skills:
            if granted_skills is not None and member.key not in granted_skills:
                not_granted.append(member.member)
                continue
            skill_bind = True if bindings is None else member.member in bindings
            if bindings is not None:
                axes[f"skill/{member.key}"] = (True, skill_bind)
            members.append(
                AgentAssemblyMember(
                    member=member.member,
                    type="skill",
                    version=version,
                    ability_type=ability_type,
                    permissions=permissions,
                    axes=AgentMemberAxes(visible=True, available=skill_bind),
                )
            )
        # 无授权视图时不产出授权计划：Subject 不写授权行（由 Core 启动核定器落实），
        # 且 GrantPlan 的 alias / instance_id 只能来自授权事实。
        if fact is not None:
            grants.append(
                GrantPlan(
                    package=package,
                    alias=fact.alias,
                    instance_id=fact.instance_id,
                    operations=tuple(selected_ops),
                    skills=tuple(item.key for item in skills),
                    scripts={item.key: () for item in skills},
                    axes=axes,
                    allowed_roots=allowed_roots,
                )
            )

    spec = AgentAssemblySpec(
        name=agent_name,
        config=config,
        members=members,
    )
    if bindings is not None:
        # 初始绑定只能从"这次真正装上的成员"里选：名字写错或选了未授予成员时
        # fail-closed，避免创建出一个"看起来选了但实际没绑"的实例。
        unknown = sorted(bindings - {item.member for item in members})
        if unknown:
            raise RenderError("invalid_binding", ",".join(unknown))
    return RenderedAssembly(
        spec=spec,
        grants=tuple(grants),
        report=RenderReport(
            missing_packages=tuple(missing),
            not_granted=tuple(not_granted),
        ),
    )
