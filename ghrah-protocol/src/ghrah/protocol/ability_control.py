# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""能力域管理面（Observer REST）的只读/写回执数据契约。

本模块只定义观察端 HTTP 管理面使用的传输模型；授权事实与写入语义仍由
``ghrah.ability`` 领域维护。所有模型严格且拒绝未知字段，TS 侧由
``scripts/export_ability_contracts.py`` 单向生成，不手写。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from ghrah.protocol.ability_tree import (
    AbilityTreeView,
    MemberAxes,
    TreeId,
    TreeKey,
    TreeModel,
)

__all__ = [
    "AbilityAdminView",
    "AbilityApiErrorCode",
    "AbilityApiErrorView",
    "AbilityApiFeatures",
    "AbilityApiStatus",
    "AbilityBoundToolView",
    "AbilityChangeView",
    "AbilityChangesPage",
    "AbilityContentResourceView",
    "AbilityExecutionView",
    "AbilityGrantPolicyView",
    "AbilityGrantView",
    "AbilityGrantWriteView",
    "AbilityInstanceVersionView",
    "AbilityInstanceView",
    "AbilityInstancesView",
    "AbilityLifecycleView",
    "AbilityMcpMemberView",
    "AbilityMcpProbeErrorView",
    "AbilityMcpProbePhase",
    "AbilityMcpProbeReason",
    "AbilityMcpProbeRequest",
    "AbilityMcpProbeView",
    "AbilityMcpDraftAuth",
    "AbilityMcpDraftProbeRequest",
    "AbilityMcpDraftProbeView",
    "AbilityMcpConnectionInput",
    "AbilityMcpServerInput",
    "AbilityMcpAbilityInput",
    "AbilityMcpInstallRequest",
    "AbilityMcpInstallMemberView",
    "AbilityMcpInstallView",
    "AbilityMcpAgentconfView",
    "AbilityMcpResourceView",
    "AbilityMcpServerInfoView",
    "AbilityMcpSnapshotView",
    "AbilityMcpToolView",
    "AbilityNamedResourceView",
    "AbilityOperationMemberView",
    "AbilityPackageCatalogView",
    "AbilityPackageDetailView",
    "AbilityPackageGroupAgentView",
    "AbilityPackageGroupProjectView",
    "AbilityPackageGroupVersionView",
    "AbilityPackageGroupView",
    "AbilityPackageGroupsView",
    "AbilityPackageVersionDetail",
    "AbilityPackageVersionProfileView",
    "AbilityPackageVersionRow",
    "AbilityPendingRespawnView",
    "AbilitySkillMemberView",
    "AbilitySurfaceEntryView",
    "AbilitySurfaceView",
    "AbilityTreeChangeResult",
    "AbilityUnboundVersionView",
    "AbilityVerifyView",
]

#: 管理面错误码（HTTP 状态由服务端映射；前端只做分支与文案）。
AbilityApiErrorCode = Literal[
    "invalid_request",
    "access_denied",
    "not_found",
    "conflict",
    "invalid_change",
    "unavailable",
    "capability_unavailable",
    "internal",
]


class AbilityApiFeatures(TreeModel):
    """管理面当前可用的功能子集；前端据此隐藏入口而不是点击后失败。"""

    tree: bool = True
    grants_write: bool = True
    versions_read: bool = True
    versions_write: bool = False
    packages_read: bool = False
    packages_install: bool = False
    mcp_probe: bool = False
    surface_write: bool = False


class AbilityApiStatus(TreeModel):
    """管理面状态；未启用时也是唯一可达端点。"""

    format: Literal["ghrah.ability-control.v1"] = "ghrah.ability-control.v1"
    api_version: int = Field(default=1, ge=1)
    ability_source: Literal["builtin", "legacy"]
    legacy_deprecated: bool = False
    operator: str | None = None
    features: AbilityApiFeatures = AbilityApiFeatures()
    reason: str | None = None


class AbilityGrantView(TreeModel):
    """关系库中的一条获授事实（操作员视角的原始快照）。"""

    alias: TreeKey
    instance_id: TreeId
    instance_revision: int = Field(ge=0)
    version_digest: str
    definition_digest: str
    members: list[str] = Field(default_factory=list)
    content: list[str] = Field(default_factory=list)
    roots: list[str] = Field(default_factory=list)
    axes: list[MemberAxes] = Field(default_factory=list)
    revision: int = Field(ge=0)
    source: Literal["admin", "deployment", "agent-default", "migration"]


class AbilityBoundToolView(TreeModel):
    """已写入的工具选择；``revision`` 是工具行代次，不是关系 revision。"""

    name: TreeKey
    alias: TreeKey
    member: TreeKey
    grant_revision: int = Field(ge=0)
    revision: int = Field(ge=0)


class AbilitySurfaceEntryView(TreeModel):
    """表面投影的一个条目；仅表示��选 ∩ 可见 ∩ 可暴露"，不等于可执行。"""

    tool_name: TreeKey
    member: TreeKey
    package: str
    static: bool = False
    available: bool = True


class AbilityPendingRespawnView(TreeModel):
    """本次运行与关系库目标事实的差；新增/扩大需下次 spawn 才生效。"""

    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)


class AbilityLifecycleView(TreeModel):
    """Agent 在当前项目中的装配与运行状态。"""

    state: Literal["running", "stopped", "unassembled"]
    requires_respawn: bool = False
    pending_reasons: list[str] = Field(default_factory=list)


class AbilityGrantPolicyView(TreeModel):
    """部署级启动策略的只读摘要；UI 不编辑。"""

    mode: Literal["replace", "merge"]
    digest: str
    rules: int = Field(ge=0)


class AbilitySurfaceView(TreeModel):
    """有效面、当前运行工具表与下次 spawn 差异。"""

    mode: Literal["auto", "static", "progressive"] = "auto"
    static: list[str] = Field(default_factory=list)
    effective: list[AbilitySurfaceEntryView] = Field(default_factory=list)
    current_runtime: list[str] | None = None
    pending_respawn: AbilityPendingRespawnView = AbilityPendingRespawnView()


class AbilityAdminView(TreeModel):
    """装配页的组合只读视图；只是同一事实的裁切，不是第五层权威。"""

    format: Literal["ghrah.ability-control.admin.v1"] = "ghrah.ability-control.admin.v1"
    project_id: TreeId
    agent_id: TreeId
    revision: int = Field(ge=0)
    run_id: str | None = None
    lifecycle: AbilityLifecycleView
    grant_policy: AbilityGrantPolicyView | None = None
    grants: list[AbilityGrantView] = Field(default_factory=list)
    bound_tools: list[AbilityBoundToolView] = Field(default_factory=list)
    surface: AbilitySurfaceView = AbilitySurfaceView()
    changes_cursor: int = Field(default=0, ge=0)


class AbilityChangeView(TreeModel):
    """一条关系修订审计记录（``ability_changes`` 的投影）。"""

    seq: int = Field(ge=0)
    agent: TreeId
    revision: int = Field(ge=0)
    reason: str
    actor: dict[str, Any] = Field(default_factory=dict)
    before_revision: int = Field(ge=0)
    version_digest: str | None = None
    source: str
    policy: str | None = None


class AbilityChangesPage(TreeModel):
    """审计分页；``next_after_seq`` 是下一页游标。"""

    format: Literal["ghrah.ability-control.changes.v1"] = "ghrah.ability-control.changes.v1"
    changes: list[AbilityChangeView] = Field(default_factory=list)
    next_after_seq: int = Field(ge=0)
    has_more: bool = False


class AbilityTreeChangeResult(TreeModel):
    """一次授权/工具写入的权威响应；失败由 HTTP 错误体表达。

    Agent 未运行时关系库仍可写（授权是 Agent 级持久事实），此时无法构造
    需要受信 run 的 ``AbilityTreeView``，``view`` 明确为 null，调用方重读
    admin/tree 或等启动后再取运行视图。
    """

    format: Literal["ghrah.ability-control.change.v1"] = "ghrah.ability-control.change.v1"
    view: AbilityTreeView | None = None
    revision: int = Field(ge=0)


class AbilityGrantWriteView(TreeModel):
    """装配期写授权的回执：只回报写入后的关系修订，不含运行投影。

    与 :class:`AbilityTreeChangeResult` 的分工：后者带 ``view``，构造它需要受信
    run 身份；本视图服务「Agent 尚未注册」的创建期写入，语义是**写事实**，
    不代表在线生效。
    """

    format: Literal["ghrah.ability-control.grant-write.v1"] = "ghrah.ability-control.grant-write.v1"
    agent_id: str
    revision: int = Field(ge=0)


class AbilityApiErrorView(TreeModel):
    """管理面错误体。"""

    code: AbilityApiErrorCode
    message: str
    detail: dict[str, Any] | None = None


class AbilityApiErrorResponse(TreeModel):
    """``{"error": {...}}`` 的统一包装。"""

    error: AbilityApiErrorView

    @model_validator(mode="after")
    def error_present(self) -> AbilityApiErrorResponse:
        """错误体必须带 code；空错误视为编程错误。"""
        if not self.error.code:
            raise ValueError("错误码不能为空")
        return self


class AbilityPackageVersionRow(TreeModel):
    """目录里的一个版本。一行一个版本，不含安装根路径。"""

    namespace: str
    name: str | None = None
    full_name: str
    title: str | None = None
    origin: Literal["builtin", "installed"]
    version: str
    member_count: int | None = Field(default=None, ge=0)
    lock_state: str
    problem: str | None = None
    shadowed_builtin: bool = False
    operations: list[str] = Field(default_factory=list)
    """该版本可申请的 operation 键（按名字排序）。"""
    grantable_operations: list[str] = Field(default_factory=list)
    """可授予的 Operation 或 MCP 成员键，排除循环控制与内部成员。"""
    skills: list[str] = Field(default_factory=list)
    """该版本可申请的 skill 键（按名字排序）。"""


class AbilityPackageCatalogView(TreeModel):
    """发行版能力目录。不含项目当前选中的版本。"""

    format: Literal["ghrah.ability-control.packages.v1"] = "ghrah.ability-control.packages.v1"
    installed_available: bool
    packages: list[AbilityPackageVersionRow] = Field(default_factory=list)


class AbilityPackageImportView(TreeModel):
    """一次能力包导入的结果。

    失败一律走错误信封，不用 ``ok=False``；这里只描述「装成了什么」。
    不含安装根路径：对外只暴露包身份与摘要。
    """

    format: Literal["ghrah.ability-control.package-import.v1"] = (
        "ghrah.ability-control.package-import.v1"
    )
    namespace: str
    name: str
    full_name: str
    version: str
    origin: Literal["installed"] = "installed"
    package_digest: str
    operation_count: int = Field(ge=0)
    skill_count: int = Field(ge=0)
    archive_format: Literal["zip"]
    source_name: str | None = None
    already_installed: bool = False
    lock_written: bool = True
    verify: AbilityVerifyView | None = None


class AbilityVerifyView(TreeModel):
    """一次安装校验的结果。差异路径是包内相对路径。"""

    ok: bool
    code: str | None = None
    message: str | None = None
    package_digest: str | None = None
    actual_digest: str | None = None
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    changed: list[str] = Field(default_factory=list)


class AbilityPackageVersionDetail(TreeModel):
    """一个包版本的可读详情。不含定义全文和文件字节。"""

    version: str
    origin: Literal["builtin", "installed"]
    title: str | None = None
    description: str | None = None
    operations: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    lock_state: str
    problem: str | None = None
    verify: AbilityVerifyView | None = None
    shadowed_builtin: bool = False
    is_latest: bool = False
    """是否该包可用的最新版本。

    版本只能从安装根下的版本目录名判断，所以「最新」由服务端按数值排序算出，
    前端不要自己比较字符串（``1.10.0`` 会被排到 ``1.9.0`` 前面）。
    """


class AbilityPackageDetailView(TreeModel):
    """两段身份的包详情。只有一段身份的包不走这条路径。"""

    format: Literal["ghrah.ability-control.package.v1"] = "ghrah.ability-control.package.v1"
    namespace: str
    name: str
    full_name: str
    versions: list[AbilityPackageVersionDetail] = Field(default_factory=list)
    latest_version: str | None = None
    """服务端判定的最新版本号；前端建模板时默认选它。"""


class AbilityContentResourceView(TreeModel):
    """包内一个静态文件的位置与摘要；``path`` 必须是包内相对路径。"""

    path: str
    media_type: str
    size: int | None = Field(default=None, ge=0)
    digest: str | None = None


class AbilityNamedResourceView(AbilityContentResourceView):
    """技能附件：在内容资源上补一个包内键。"""

    key: str


class AbilityExecutionView(TreeModel):
    """一次调用的执行约束；只读镜像定义面的 ``execution``。"""

    mode: Literal["request"]
    timeout_ms: int = Field(ge=1)
    cancellation: Literal["cooperative", "unsupported"]
    on_revoke: Literal["drain", "request_cancel"]
    retry: Literal["never"]


class AbilityMcpMemberView(TreeModel):
    """MCP 成员的服务器引用与远端原始工具名；不含连接参数。"""

    server: str
    tool: str


class AbilityOperationMemberView(TreeModel):
    """版本画像里的一个可执行成员；字段是定义面的只读裁切。"""

    key: str
    title: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    effects: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    resources: dict[str, Any]
    permissions: dict[str, Any]
    expose: bool = True
    execution: AbilityExecutionView
    mcp: AbilityMcpMemberView | None = None
    entry: AbilityContentResourceView | None = None


class AbilitySkillMemberView(TreeModel):
    """版本画像里的一个技能成员：正文与三类附件的包内相对路径。"""

    key: str
    title: str
    description: str
    tags: list[str] = Field(default_factory=list)
    body: AbilityContentResourceView
    assets: list[AbilityNamedResourceView] = Field(default_factory=list)
    references: list[AbilityNamedResourceView] = Field(default_factory=list)
    scripts: list[AbilityNamedResourceView] = Field(default_factory=list)


class AbilityMcpSnapshotView(TreeModel):
    """已安装 MCP 包的安装快照健康；``server`` 是 agentconf 服务器名，不是 URL。"""

    server: str
    fetched_at: str
    stale: bool
    last_error: str | None = None


class AbilityPackageVersionProfileView(TreeModel):
    """一个能力包版本的只读画像：包级事实 + 成员明细 + MCP 快照。

    只出现在版本画像端点
    ``GET /ability-packages/{namespace}/{name}/versions/{version}``；
    旧目录/详情端点形状不变。``path`` 一律包内相对路径，不返回安装根。
    """

    format: Literal["ghrah.ability-control.package-version.v1"] = (
        "ghrah.ability-control.package-version.v1"
    )
    namespace: str
    name: str
    full_name: str
    version: str
    origin: Literal["builtin", "installed"]
    definition_origin: Literal["source", "mcp"] | None = None
    title: str | None = None
    description: str | None = None
    lock_state: str
    problem: str | None = None
    shadowed_builtin: bool = False
    verify: AbilityVerifyView | None = None
    mcp: AbilityMcpSnapshotView | None = None
    operations: list[AbilityOperationMemberView] = Field(default_factory=list)
    skills: list[AbilitySkillMemberView] = Field(default_factory=list)


#: 探测阶段；与 Core ``probe_server`` 报告的阶段一致。
AbilityMcpProbePhase = Literal[
    "config",
    "connect",
    "initialize",
    "list_tools",
    "list_resources",
]

#: 探测失败的封闭分类；前端按该枚举映射固定文案。
AbilityMcpProbeReason = Literal[
    "config_invalid",
    "server_not_configured",
    "credential_missing",
    "unsupported_transport",
    "sdk_unavailable",
    "agentconf_unavailable",
    "connect_failed",
    "auth_failed",
    "endpoint_not_found",
    "method_not_allowed",
    "rate_limited",
    "server_error",
    "timeout",
    "protocol_error",
    "too_large",
    "probe_in_progress",
    "probe_busy",
    "internal",
]


class AbilityMcpProbeRequest(TreeModel):
    """MCP 探测请求；只接受超时与是否查询资源，不接受 URL/凭据。"""

    timeout_ms: int = Field(default=5000, ge=1000, le=10000)
    include_resources: bool = False


class AbilityMcpServerInfoView(TreeModel):
    """对端 ``server_info``；握手失败时两个字段都可能为空。"""

    name: str | None = None
    version: str | None = None


class AbilityMcpToolView(TreeModel):
    """探测列出的一个远端工具；schema 原样透传，不执行。"""

    name: str
    title: str | None = None
    description: str | None = None
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    read_only_hint: bool | None = None


class AbilityMcpResourceView(TreeModel):
    """探测列出的一个远端资源清单项；不含资源正文。"""

    uri: str
    name: str
    title: str | None = None
    description: str | None = None
    mime_type: str | None = None
    size: int | None = Field(default=None, ge=0)


class AbilityMcpProbeErrorView(TreeModel):
    """探测失败的封闭分类；``message`` 已脱敏，不承诺可翻译。"""

    reason: AbilityMcpProbeReason
    message: str
    http_status: int | None = Field(default=None, ge=100, le=599)
    hint: str | None = None


class AbilityMcpProbeView(TreeModel):
    """一次只读探测的结果；成功与失败共用同一形状，HTTP 一律 200。"""

    format: Literal["ghrah.ability-control.mcp-probe.v1"] = "ghrah.ability-control.mcp-probe.v1"
    namespace: str
    name: str
    version: str
    server: str
    transport: Literal["streamable_http"] = "streamable_http"
    ok: bool
    phase: AbilityMcpProbePhase
    elapsed_ms: int = Field(ge=0)
    protocol_version: str | None = None
    server_info: AbilityMcpServerInfoView | None = None
    tools: list[AbilityMcpToolView] = Field(default_factory=list)
    tool_count: int = Field(ge=0)
    truncated: bool = False
    resources_supported: bool = False
    resources: list[AbilityMcpResourceView] = Field(default_factory=list)
    resource_count: int = Field(ge=0)
    error: AbilityMcpProbeErrorView | None = None

    @model_validator(mode="after")
    def error_matches_ok(self) -> AbilityMcpProbeView:
        """成功时不得带错误；失败时必须给出分类错误。"""
        if self.ok and self.error is not None:
            raise ValueError("探测成功时 error 必须为 null")
        if not self.ok and self.error is None:
            raise ValueError("探测失败时必须给出 error")
        return self


class AbilityMcpDraftAuth(TreeModel):
    """草稿探测的认证方式；``key`` 或 ``provider_id`` 只随请求提交，不在响应里回传。"""

    mode: Literal["bearer", "header", "provider"] = "bearer"
    header: str | None = Field(default=None, min_length=1)
    key: str = Field(default="", min_length=0, repr=False)
    provider_id: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def header_matches_mode(self) -> AbilityMcpDraftAuth:
        """每种认证模式只接受对应的凭据来源。"""
        if self.mode == "provider":
            if not self.provider_id or self.header is not None or self.key:
                raise ValueError("provider 模式必须提供 provider_id，且不接受 header/key")
            return self
        if not self.key:
            raise ValueError("bearer/header 模式必须提供 key")
        if self.provider_id is not None:
            raise ValueError("bearer/header 模式不接受 provider_id")
        if self.mode == "header" and not self.header:
            raise ValueError("header 模式必须提供 header")
        if self.mode == "bearer" and self.header:
            raise ValueError("bearer 模式不接受 header")
        return self


class AbilityMcpDraftProbeRequest(TreeModel):
    """添加 MCP 向导的草稿探测；不要求 agentconf 已有记录。"""

    url: str = Field(min_length=1)
    auth: AbilityMcpDraftAuth
    timeout_ms: int = Field(default=5000, ge=1000, le=10000)
    include_resources: bool = False


class AbilityMcpDraftProbeView(TreeModel):
    """草稿探测结果；成功与失败同形，HTTP 层一律 200。"""

    format: Literal["ghrah.ability-control.mcp-draft-probe.v1"] = (
        "ghrah.ability-control.mcp-draft-probe.v1"
    )
    ok: bool
    phase: AbilityMcpProbePhase
    elapsed_ms: int = Field(ge=0)
    protocol_version: str | None = None
    server_info: AbilityMcpServerInfoView | None = None
    tools: list[AbilityMcpToolView] = Field(default_factory=list)
    tool_count: int = Field(ge=0)
    resources: list[AbilityMcpResourceView] = Field(default_factory=list)
    resource_count: int = Field(ge=0)
    resources_supported: bool = False
    truncated: bool = False
    error: AbilityMcpProbeErrorView | None = None

    @model_validator(mode="after")
    def error_matches_ok(self) -> AbilityMcpDraftProbeView:
        """成功时不得带错误；失败时必须给出分类错误。"""
        if self.ok and self.error is not None:
            raise ValueError("探测成功时 error 必须为 null")
        if not self.ok and self.error is None:
            raise ValueError("探测失败时必须给出 error")
        return self


class AbilityMcpConnectionInput(TreeModel):
    """安装时提交的连接信息；只用于本次探测与保存，不在安装产物里。"""

    url: str = Field(min_length=1)
    auth: AbilityMcpDraftAuth
    timeout_ms: int = Field(default=5000, ge=1000, le=10000)


class AbilityMcpServerInput(TreeModel):
    """agentconf MCP 服务的身份与显示信息。"""

    ref: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$", max_length=64)
    display_name: str | None = Field(default=None, min_length=1)
    vendor: str | None = Field(default=None, min_length=1)


class AbilityMcpAbilityInput(TreeModel):
    """页面生成的 Ability 身份；版本缺省时由安装器按冲突叠加。"""

    namespace: Literal["mcp"] = "mcp"
    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$", max_length=64)
    version: str | None = Field(
        default=None,
        pattern=r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$",
    )
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    prefix: str = Field(default="", pattern=r"^[a-z0-9_]*$", max_length=64)


class AbilityMcpInstallRequest(TreeModel):
    """由页面选中的工具安装一个 MCP Ability。"""

    connection: AbilityMcpConnectionInput
    server: AbilityMcpServerInput
    tools: list[str] = Field(min_length=1)
    ability: AbilityMcpAbilityInput

    @model_validator(mode="after")
    def tools_are_unique(self) -> AbilityMcpInstallRequest:
        """一个工具只能出现一次；顺序不影响成员键。"""
        if len(set(self.tools)) != len(self.tools):
            raise ValueError("tools 不允许重复")
        return self


class AbilityMcpInstallMemberView(TreeModel):
    """安装回执里的一个成员；只暴露成员身份，不含连接与凭据。"""

    member: str
    type: Literal["mcp"] = "mcp"
    server: str
    tool: str
    read_only: bool = False


class AbilityMcpAgentconfView(TreeModel):
    """本次安装落库的 agentconf 连接身份；不含密钥与 URL。"""

    provider_id: str
    server_id: str


class AbilityMcpInstallView(TreeModel):
    """安装回执：实际安装的版本、成员与 agentconf 记录。"""

    format: Literal["ghrah.ability-control.mcp-install.v1"] = "ghrah.ability-control.mcp-install.v1"
    package: str
    version: str
    digest: str
    members: list[AbilityMcpInstallMemberView] = Field(default_factory=list)
    member_count: int = Field(ge=0)
    version_bumped: bool = False
    already_installed: bool = False
    agentconf: AbilityMcpAgentconfView


class AbilityInstanceVersionView(TreeModel):
    """项目里已提交的一个版本，以及它是否为实例当前选择。"""

    digest: str
    definition_digest: str | None = None
    member_count: int | None = Field(default=None, ge=0)
    selected: bool = False
    problem: str | None = None


class AbilityInstanceView(TreeModel):
    """一个项目实例及其同身份的版本。不返回实例根路径。"""

    instance_id: str
    revision: int = Field(ge=0)
    selected_digest: str
    full_name: str | None = None
    title: str | None = None
    member_count: int | None = Field(default=None, ge=0)
    problem: str | None = None
    versions: list[AbilityInstanceVersionView] = Field(default_factory=list)


class AbilityUnboundVersionView(TreeModel):
    """已提交、但没有任何实例按身份引用的版本。"""

    digest: str
    full_name: str | None = None
    definition_digest: str | None = None
    member_count: int | None = Field(default=None, ge=0)
    problem: str | None = None


class AbilityInstancesView(TreeModel):
    """项目关系库中的实例与版本。只读，不改变当前选择。"""

    format: Literal["ghrah.ability-control.instances.v1"] = "ghrah.ability-control.instances.v1"
    project_id: TreeId
    instances: list[AbilityInstanceView] = Field(default_factory=list)
    unbound_versions: list[AbilityUnboundVersionView] = Field(default_factory=list)


class AbilityPackageGroupProjectView(TreeModel):
    """一个版本在项目关系库中的提交与实例事实。没有提交时 ``committed`` 为假。"""

    committed: bool
    digest: str | None = None
    instance_id: TreeId | None = None
    selected: bool = False
    instance_revision: int | None = Field(default=None, ge=0)


class AbilityPackageGroupAgentView(TreeModel):
    """一个版本所在实例有没有授予这个 Agent。没有授予时 ``alias`` 为空。"""

    granted: bool
    alias: TreeKey | None = None


class AbilityPackageGroupVersionView(TreeModel):
    """包组里的一个版本。发行版、项目和 Agent 共用这一行，只填当前范围的事实。"""

    version: str | None = None
    origin: Literal["builtin", "installed"] | None = None
    ability_type: Literal["kernel", "external"] = "external"
    """``kernel`` = 内置内核件（随源码发布、没有版本概念）；
    ``external`` = 外部安装的能力件（有版本、以 ``latest_version`` 为准）。"""
    lock_state: str | None = None
    problem: str | None = None
    shadowed_builtin: bool = False
    is_latest: bool = False
    """是否该包的最新版本；由服务端按版本号数值排序判定。"""
    operations: list[str] = Field(default_factory=list)
    """该版本可申请的 operation 键。"""
    grantable_operations: list[str] = Field(default_factory=list)
    """可授予的 Operation 或 MCP 成员键，排除循环控制与内部成员。"""
    path_operations: list[str] = Field(default_factory=list)
    """已提交版本中需要文件授权根的可授予成员键。"""
    default_allowed_roots: list[str] | None = None
    """Agent 新增授权预览。空列表表示本实例没有可用的部署默认根。"""
    skills: list[str] = Field(default_factory=list)
    """该版本可申请的 skill 键。"""
    member_count: int | None = Field(default=None, ge=0)
    project: AbilityPackageGroupProjectView | None = None
    agent: AbilityPackageGroupAgentView | None = None


class AbilityPackageGroupView(TreeModel):
    """一个 ``namespace.name`` 包组。定义面找不到的已提交版本仍留在组里。"""

    namespace: str | None = None
    name: str | None = None
    full_name: str | None = None
    title: str | None = None
    ability_type: Literal["kernel", "external"] = "kernel"
    """包的种类：内核件（无版本）或外部安装的能力件（有版本）。"""
    versions: list[AbilityPackageGroupVersionView] = Field(default_factory=list)
    latest_version: str | None = None
    """服务端判定的最新版本号；内核件恒为 ``None``。"""
    operations: list[str] = Field(default_factory=list)
    """可选版本的 operation 键：能力件取最新版本，内核件取其唯一版本。"""
    skills: list[str] = Field(default_factory=list)
    """可选版本的 skill 键；口径同上。"""


class AbilityPackageGroupsView(TreeModel):
    """按包身份对齐后的只读名单。``scope`` 决定行上哪些事实有值。"""

    format: Literal["ghrah.ability-control.package-groups.v1"] = (
        "ghrah.ability-control.package-groups.v1"
    )
    scope: Literal["distribution", "project", "agent"]
    installed_available: bool
    project_id: TreeId | None = None
    agent_id: TreeId | None = None
    groups: list[AbilityPackageGroupView] = Field(default_factory=list)

    @model_validator(mode="after")
    def scope_facts(self) -> AbilityPackageGroupsView:
        """发行版不带项目或 Agent；项目范围不带授予；Agent 范围两者都要有。"""
        if self.scope == "distribution":
            if self.project_id is not None or self.agent_id is not None:
                raise ValueError("发行版范围不带项目或 Agent")
            self._require(project=False, agent=False)
        elif self.scope == "project":
            if self.project_id is None or self.agent_id is not None:
                raise ValueError("项目范围只带项目")
            self._require(project=True, agent=False)
        else:
            if self.project_id is None or self.agent_id is None:
                raise ValueError("Agent 范围必须带项目和 Agent")
            self._require(project=True, agent=True)
        return self

    def _require(self, *, project: bool, agent: bool) -> None:
        for group in self.groups:
            for version in group.versions:
                has_project = version.project is not None
                has_agent = version.agent is not None
                if has_project != project or has_agent != agent:
                    raise ValueError("版本行的项目或 Agent 事实与范围不一致")
