# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""启动物化：把一次 spawn 的模板与策略变成可运行工具表。

这是启动核定的生产接线层：解析本次启动涉及的包实例、登记已提交版本、执行
``desired_grants``/``apply_grants``、按唯一命名规则选择工具，再把“获授 ∩ 已选
∩ 可暴露 ∩ 可用”的成员实例化成 Agent 工具。

边界：

- 循环控制成员（``conversation`` / ``end_task``）仍由 Agent 原控制机制提供，
  不进入 Ability 关系库，也不按授权面裁剪；
- 工具 schema 与描述来自**已提交版本的定义面**，不从实现脚本二次读取；
- 内置执行实例由固定类装配，安装包由显式本地 Provider 加载；
- 未配置策略时不授予任何能力；模板只决定“申请哪些成员”，不自行生效。
  已配置迁移或管理员事实的存量 Agent，在未配置策略时按既有事实启动（不扩权）。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import partial
from importlib import import_module
from os.path import commonpath
from pathlib import Path
from typing import Any

from ghrah.protocol.ability_tree import BindToolRequest, TreeId, TreeKey, UnbindToolRequest
from ghrah.protocol.views.core import AGENT_CONTROL_MEMBER_KEYS
from pydantic import TypeAdapter, ValidationError

from ghrah.ability.access.backends import file_member_paths
from ghrah.ability.access.facts import GrantFacts, stored_facts
from ghrah.ability.access.identity import validate_agent_id
from ghrah.ability.access.policy import GrantPolicy
from ghrah.ability.access.reconcile import (
    GrantInstance,
    GrantReconcileError,
    apply_grants,
    desired_grants,
)
from ghrah.ability.access.store import (
    AbilityAccessStore,
    AccessError,
    AccessIdentity,
    GrantRecord,
    MemberFence,
)
from ghrah.ability.execution.ability_build import instantiate_resolved_abilities
from ghrah.ability.execution.directory import (
    WorkingDirectory,
    WorkingDirectoryError,
    prepare_working_paths,
)
from ghrah.ability.execution.execution_services import ExecutionServices
from ghrah.ability.execution.hooks import Hook, HookResult, HookScope
from ghrah.ability.execution.invocation import (
    InvocationIdentity,
    MemberReference,
    OperationCall,
)
from ghrah.ability.execution.shell import ConfinedShellRunner, ShellGrant
from ghrah.ability.loading.ability_roots import builtin_root
from ghrah.ability.loading.ability_schema import AbilityDefinition
from ghrah.ability.permissions.authority.intent import permission_facts, with_working_roots
from ghrah.ability.permissions.authority.model import (
    PermissionFacts,
    deployment_roots,
    intersect_roots,
)
from ghrah.ability.permissions.authority.provider import PermissionPolicyProvider
from ghrah.ability.permissions.authority.reviewer import PermissionReviewer
from ghrah.ability.permissions.authority.shadow import record_sample
from ghrah.ability.permissions.hitl import HITLRequiredAbility, PermissionDeniedAbility
from ghrah.ability.permissions.scope import resolve_effective_permission
from ghrah.ability.permissions.shell_allow import ShellAllowLookup
from ghrah.ability.surface.assembly import SurfaceThresholds
from ghrah.ability.surface.naming import META_TOOL_NAMES, assign_tool_names
from ghrah.ability.surface.projection import project_grants, project_surface
from ghrah.ability.surface.types import SurfaceEntry
from ghrah.ability.versions import AbilityVersion, capture_ability_version
from ghrah.manifest.resolver import ResolvedAbility, ResolvedAgent
from ghrah.types.results import ActionOutcome, ActionResult

__all__ = [
    "CONTROL_HANDLERS",
    "ProjectedAbility",
    "StartupGrantError",
    "StartupGrantMaterializer",
    "StartupMaterialization",
    "StartupToolBinding",
]

logger = logging.getLogger(__name__)

CONTROL_HANDLERS: frozenset[str] = AGENT_CONTROL_MEMBER_KEYS
"""循环控制成员：不属于能力包授权面，不写入关系库。"""

ONLINE_QUERY_PACKAGE = "ghrah.cluster"
ONLINE_QUERY_TOOL = "query_agents"
ONLINE_QUERY_INSTANCE = "ghrah-cluster"


class StartupGrantError(RuntimeError):
    """启动物化失败；失败即失败，不回退到模板自动授予。"""


class AuthorizedToolTable(list):
    """由授权装配边界产出的工具表。

    builtin 模式下 ``SupervisorActor.spawn_agent`` 只接受这一种表：普通
    ``list`` 意味着调用方在边界之外自行拼装工具，绕过关系库、策略与执行
    接纳。继承 ``list`` 是为了让环境快照注入、``session_info`` 回填等原地
    处理继续可用，同时保留“来自边界”的身份。
    """

    def __init__(self, abilities: Iterable[Any] = (), *, ability_content: Any = None) -> None:
        super().__init__(abilities)
        self.ability_content = ability_content
        self.tool_surface = None
        self._bound_run = ""
        self.directory: WorkingDirectory | None = None
        self.path_tools: dict[str, tuple[MemberReference, tuple[str, ...]]] = {}

    @property
    def bound_run(self) -> str:
        """本次装配绑定的受信 run；空串表示尚未完成注册绑定。"""
        return self._bound_run

    def bind_run(self, run: str) -> None:
        """把注册完成的受信代次固定到表内每个投影工具。"""
        if not run or (self._bound_run and self._bound_run != run):
            raise StartupGrantError("Cannot rebind a tool table from an earlier run")
        for ability in self:
            bind = getattr(ability, "bind_run", None)
            if callable(bind):
                bind(run)
        if self.ability_content is not None:
            self.ability_content.bind_run(run)
        if self.tool_surface is not None:
            self.tool_surface.bind_run(run)
        self._bound_run = run


@dataclass(frozen=True)
class StartupToolBinding:
    """一次启动选定的工具与成员映射。

    Attributes:
        alias: 能力别名。
        member: Operation 键。
        tool_name: 模型可见的工具名。
    """

    alias: str
    member: str
    tool_name: str
    member_type: str = "operation"


@dataclass(frozen=True)
class StartupMaterialization:
    """启动物化的结果。

    Attributes:
        abilities: 可交给 Agent 的工具实例（含循环控制成员）。
        tools: 本次选定的工具与成员映射。
        revision: 核定后的 Agent 关系修订。
        granted: 实际写入过获授变更的 alias。
        revoked: 实际撤销的 alias。
    """

    abilities: AuthorizedToolTable
    tools: tuple[StartupToolBinding, ...]
    revision: int
    granted: tuple[str, ...]
    revoked: tuple[str, ...]

    def bind_run(self, run: str) -> None:
        """把本次运行的受信 run 绑定到所有投影工具上（Agent 注册完成后调用）。"""
        self.abilities.bind_run(run)


class _ProjectedHook(Hook):
    """把执行对象的 Hook 固定到同一实例/成员，避免不同工具的权限相互污染。"""

    def __init__(self, inner: Hook, member: MemberReference) -> None:
        self.inner, self.member = inner, member
        self.scope = HookScope(
            points=inner.scope.points if inner.scope is not None else frozenset({inner.hook_point}),
            target_abilities=frozenset({member.member}),
        )

    async def should_trigger(self, call: OperationCall, services: ExecutionServices) -> bool:
        return call.member == self.member and (
            self.inner.scope is not None or await self.inner.should_trigger(call, services)
        )

    async def execute(
        self, call: OperationCall, services: ExecutionServices, result: ActionResult | None = None
    ) -> HookResult:
        if not await self.should_trigger(call, services):
            return HookResult.continue_()
        return await self.inner.execute(call, services, result)


class ProjectedAbility:
    """把执行实例包装成固定工具名与定义面 schema 的模型工具。

    工具名由表面命名算法分配，可能与成员键不同；执行仍委托给本地装配出的
    实例，调用入口只按这张映射表查成员，不从模型传入的名字反推模块。

    这里同时是**受信身份的装配边界**：调用对象里的成员引用与身份在执行前
    被替换为启动时捕获的事实（实例、别名、成员键、版本摘要、项目与 run），
    调用方（ActorAgent／执行器）无权改写。run 由 :meth:`bind_run` 在 Agent
    注册完成后补齐——绑定之前是空串，接纳层按“旧对象不得借用新 run”拒绝
    不匹配的调用。
    """

    def __init__(
        self,
        inner: Any,
        *,
        tool_name: str,
        tool_schema: dict[str, Any],
        member: str = "",
        member_reference: MemberReference | None = None,
        member_type: str = "operation",
        identity: InvocationIdentity | None = None,
        admission: Any = None,
        current_run: Any = None,
        input_model: Any = None,
        permission_reviewer: Any = None,
        directory_preparer: Any = None,
    ) -> None:
        self._inner = inner
        self._tool_name = tool_name
        self._tool_schema = tool_schema
        self._member = member
        self._member_reference = member_reference or MemberReference(member=member)
        self._member_type = member_type
        self._identity = identity or InvocationIdentity()
        self._admission = admission
        self._run_resolver = current_run
        self._input_model = input_model
        self._permission_reviewer = permission_reviewer
        self._directory_preparer = directory_preparer

    @property
    def name(self) -> str:
        """模型可见的工具名。"""
        return self._tool_name

    @property
    def permission_reviewer(self) -> Any:
        """该成员的权限审查器；``legacy`` 模式下为 ``None``。"""
        return self._permission_reviewer

    @property
    def member(self) -> str:
        """该工具固定的成员键；执行器按它解析路径参数，不从工具名反推。"""
        return self._member

    @property
    def member_type(self) -> str:
        """成员类型（``operation`` / ``mcp``）；执行器按它选择调用通道。"""
        return self._member_type

    @property
    def member_reference(self) -> MemberReference:
        """启动时固定的成员引用（实例、别名、成员键、版本摘要）。"""
        return self._member_reference

    @property
    def bound_run(self) -> str:
        """装配边界绑定的受信 run；空串表示尚未绑定。"""
        return self._identity.run

    def bind_run(self, run: str) -> None:
        """在 Agent 注册完成后绑定本次运行的受信 run。

        绑定前调用对象里的 run 为空；绑定后接纳层要求当前 run 与它一致，
        旧运行留下的工具对象不能借新 run 继续执行。
        """
        if not run or (self._identity.run and self._identity.run != run):
            raise StartupGrantError("Cannot rebind a tool from an earlier run")
        self._identity = replace(self._identity, run=run)

    @property
    def invocation_identity(self) -> InvocationIdentity:
        """装配者固定的受信身份，供 Agent 级 Hook 读取。"""
        return self._identity

    @property
    def bound_agent(self) -> str:
        """返回装配时固定的稳定主体。"""
        return self._identity.agent

    def prepare_call(self, call: OperationCall) -> OperationCall:
        """在 Hook 之前固定成员和身份；调用参数无权覆盖。"""
        return replace(call, member=self._member_reference, identity=self._identity)

    def check_call(self, call: OperationCall, services: ExecutionServices) -> ActionResult | None:
        """未绑定运行代次或权限硬拒绝时不进入审批。"""
        if self._admission is not None and not self._identity.run:
            return ActionResult(
                outcome=ActionOutcome.FAILURE, data={"error": "Trusted run is not bound"}
            )
        if self._run_resolver is not None:
            try:
                current = self._run_resolver()
            except AccessError:
                current = None
            if not current or current != self._identity.run:
                return ActionResult(
                    outcome=ActionOutcome.FAILURE,
                    data={"error": "Tool belongs to an earlier run of this Agent"},
                )
        check = getattr(self._inner, "check_call", None)
        if self._input_model is not None:
            try:
                self._input_model.model_validate(call.arguments)
            except ValidationError:
                return ActionResult(
                    ActionOutcome.FAILURE,
                    {"error": "Invalid arguments; check describe_tool's input_schema"},
                )
        return check(call, services) if callable(check) else None

    async def prepare_arguments(self, call: OperationCall) -> OperationCall:
        """归一化本次调用，并在效果边界重新核对当前目录。"""
        if self._directory_preparer is not None:
            return await self._directory_preparer(call)
        prepare = getattr(self._inner, "prepare_arguments", None)
        return await prepare(call) if callable(prepare) else call

    async def execute(self, call: OperationCall, services: ExecutionServices) -> Any:
        """先做执行接纳，再委托给本地执行实例。

        成员引用与受信身份在执行前被替换为装配时捕获的事实；接纳在 HITL
        钩子之后运行：审批只决定“范围外的调用要不要问人”，关系与授予范围的
        复核不能被审批跳过——撤销、重新选择与越界在此最后兜底，失败时没有
        副作用。
        """
        call = self.prepare_call(call)
        reviewer = self._permission_reviewer
        shadow = reviewer is not None and not reviewer.enforce
        denied = self.check_call(call, services)
        if denied is not None:
            if shadow:
                record_sample(call, "admission_rejected", check="call")
            return denied
        try:
            call = await self.prepare_arguments(call)
        except WorkingDirectoryError as error:
            if shadow:
                record_sample(call, "admission_rejected", check="directory")
            return ActionResult(ActionOutcome.FAILURE, {"error": str(error)})
        if self._admission is not None:
            error = await self._admission(call)
            if error is not None:
                if shadow:
                    record_sample(call, "admission_rejected", check="grant")
                return ActionResult(
                    outcome=ActionOutcome.FAILURE,
                    data={"error": error},
                )
        return await self._inner.execute(call, services)

    def bind_tool(self) -> dict[str, Any]:
        """返回来自定义面的固定 tool schema。"""
        return self._tool_schema

    def get_hooks(self) -> list[Any]:
        """沿用执行实例的 Hook，并绑定到实际物化的实例和成员。

        同一 Agent 的其他文件工具不能拿自己的权限检查器审查本成员。
        """
        return [_ProjectedHook(hook, self._member_reference) for hook in self._inner.get_hooks()]

    def get_default_state(self) -> dict[str, Any]:
        """沿用执行实例的默认状态。"""
        return dict(self._inner.get_default_state())

    def __getattr__(self, item: str) -> Any:
        """其余属性（如环境快照读取的 checker）继续指向执行实例。"""
        return getattr(self._inner, item)


@dataclass(frozen=True)
class RegisteredPackage:
    """一次启动捕获并登记后的包实例事实。

    Attributes:
        alias: 包在 Agent 内的能力别名（容器名）。
        package: 包身份全名。
        instance: 启动核定与关系库写入使用的实例事实。
        version: 已提交的包版本，含定义面与实现摘要。
    """

    alias: str
    package: str
    instance: GrantInstance
    version: AbilityVersion


async def register_package_instance(
    *,
    store: AbilityAccessStore,
    actor: AccessIdentity,
    catalog: Any,
    package: str,
    members: set[str],
    workspace_root: str | None,
    source: Any = None,
    filesystem_roots: tuple[str, ...] = (),
    invalidate_grants: bool = True,
    retain_existing_roots: bool = False,
) -> RegisteredPackage:
    """捕获包版本并登记实例；启动核定与迁移 bootstrap 共用这一条登记路径。

    模板与迁移只提供身份（包名与成员键）；版本、内容与定义以捕获结果为准，
    之后核定只读这些已提交事实。同一版本重复提交是幂等的。

    Args:
        store: 授权关系库。
        actor: 操作员身份（启动核定用 deployment，迁移用 migration）。
        catalog: ``load_ability_definitions()`` 的目录面。
        package: 包身份全名（``ghrah.fs``）。
        members: 本次需要的成员键集合，用于校验路径资源成员需要授予根。
        workspace_root: 工作区根；未配置 ``filesystem_roots`` 时作为授予根。
        invalidate_grants: 实例版本/根变化时是否撤销其它 Agent 的既有授予。
            迁移与「无策略存量模式」必须传 False：它们唯一的重建源就是既有
            关系行，撤销后无从重建。

    Returns:
        已登记实例与版本。

    Raises:
        StartupGrantError: 包未找到、内置树不可读、路径资源成员缺授予根。
    """
    entry = next(
        ((key, item) for key, item in catalog.items() if item.identity.full_name == package),
        None,
    )
    if entry is None:
        raise StartupGrantError(f"未找到能力包：{package}")
    container, container_definition = entry
    if source is not None:
        version = source.capture_package(package)
    else:
        root = builtin_root().path
        if root is None:
            raise StartupGrantError("内置能力树不是可读目录，无法捕获版本")
        package_root = root / container
        version = capture_ability_version(
            (package_root / "ability.yaml").read_text(encoding="utf-8"), root=package_root
        )
    definition = version.definition().model_dump(mode="json")
    path_members = sorted(member for member in members if file_member_paths(definition, member))
    roots = tuple(sorted({str(Path(p).resolve()) for p in filesystem_roots}))
    if any(not Path(p).is_absolute() for p in filesystem_roots):
        raise StartupGrantError("文件沙盒根必须是绝对路径")
    has_path_members = any(file_member_paths(definition, key) for key in definition["operations"])
    if not roots or not has_path_members:
        roots = (str(Path(workspace_root).resolve()),) if workspace_root else ()
    try:
        instance_root = Path(commonpath(roots)) if roots else None
    except ValueError as error:
        raise StartupGrantError("文件沙盒根必须位于同一文件系统盘符") from error
    if not roots and path_members:
        raise StartupGrantError(
            f"包 {package} 的路径资源成员需要显式 workspace_root 或 filesystem_roots "
            f"才能授予：{path_members}"
        )
    await store.commit_version(actor, version)
    instance_id = _instance_id(package)
    expected_revision = 0
    try:
        existing = await store.instance(instance_id)
        expected_revision = int(existing["revision"])
        if retain_existing_roots and existing["digest"] == version.digest and existing["root"]:
            previous = Path(existing["root"])
            instance_root = (
                Path(commonpath((previous, instance_root))) if instance_root else previous
            )
            invalidate_grants = False
    except AccessError:
        expected_revision = 0
    await store.select_instance(
        actor,
        instance_id,
        version.digest,
        instance_root,
        expected_revision=expected_revision,
        invalidate_grants=invalidate_grants,
    )
    alias = TypeAdapter(TreeKey).validate_python(container_definition.container_name)
    instance = GrantInstance(
        alias=alias,
        package=package,
        instance_id=instance_id,
        version_digest=version.digest,
        definition=definition,
        allowed_roots=roots,
    )
    return RegisteredPackage(alias=alias, package=package, instance=instance, version=version)


class StartupGrantMaterializer:
    """按模板与策略物化一次 spawn 的授权与工具表。"""

    def __init__(
        self,
        *,
        store: AbilityAccessStore,
        source: Any,
        actor: AccessIdentity,
        policy: GrantPolicy | None,
        workspace_root: str | None,
        filesystem_roots: tuple[str, ...] = (),
        auto_approve_abilities: tuple[str, ...] = (),
        require_approval_by_default: bool = True,
        command_runner: Any = None,
        safe_extra_commands: tuple[str, ...] = (),
        safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...] = (),
        shell_cwd_provider: Any = None,
        shell_allow_lookup: ShellAllowLookup | None = None,
        mcp_deployment: Any = None,
        surface_thresholds: SurfaceThresholds | None = None,
        surface_search_limit: int = 8,
        surface_loaded_limit: int = 8,
        binding_state: Any = None,
        permission_authority: str = "legacy",
        working_directory_provider: Any = None,
    ) -> None:
        if policy is not None and not isinstance(policy, GrantPolicy):
            raise TypeError("policy 必须是 GrantPolicy 或 None")
        if permission_authority not in {"legacy", "shadow", "v2"}:
            raise ValueError("permission_authority 必须是 legacy / shadow / v2")
        self._store = store
        self._source = source
        self._store.set_version_availability(source.version_available)
        self._actor = actor
        self._policy = policy
        self._workspace_root = workspace_root
        self._filesystem_roots = filesystem_roots
        self._permission_authority = permission_authority
        self._directory_provider = working_directory_provider
        self._directories: dict[str, tuple[str, WorkingDirectory]] = {}
        self._auto_approve_abilities = auto_approve_abilities
        self._require_approval_by_default = require_approval_by_default
        self._command_runner = command_runner
        self._shell_cwd_provider = shell_cwd_provider
        self._shell_allow_lookup = shell_allow_lookup
        self._safe_extra_commands = safe_extra_commands
        self._safe_extra_sub_commands = safe_extra_sub_commands
        self._mcp_deployment = mcp_deployment
        self._content_services: dict[str, list[Any]] = {}
        self._surface_services: dict[str, list[Any]] = {}
        self._surface_thresholds = surface_thresholds
        self._surface_search_limit = surface_search_limit
        self._surface_loaded_limit = surface_loaded_limit
        self._binding_state = binding_state
        """成员绑定状态的读写接缝（权威：实例快照 ``agent_instances.members``）。"""

    def registration(self, agent: str) -> Any:
        """返回从授权核定到运行绑定的库级独占范围。"""
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def reserved() -> Any:
            async with self._store.startup_registration(self._actor, agent) as registration:
                try:
                    yield registration
                except BaseException:
                    await self.close_agent_resources(agent)
                    raise

        return reserved()

    async def close_agent_resources(self, agent: str) -> None:
        """先停止本次主体资源接纳，再释放其会话；不关闭共享配置源或关系库。"""
        self._directories.pop(agent, None)
        for surface in self._surface_services.pop(agent, []):
            await surface.close()
        providers = self._content_services.pop(agent, [])
        services = [p.mcp_service for p in providers if p.mcp_service is not None]
        for service in services:
            service.stop_admission()
        for service in services:
            await service.close()

    def resolve_agent(self, manifest: Any, *, runtime_name: str | None = None) -> ResolvedAgent:
        """使用同一包来源解析子 Agent，保留显式安装根与已选版本。"""
        return self._source.resolver().resolve(manifest, runtime_name=runtime_name)

    async def release_registration(self, agent: str) -> None:
        """运行已停止后解除主体占位；持久授权保留供显式恢复。"""
        await self.close_agent_resources(agent)
        await self._store.release_registration(self._actor, agent)

    def content_provider(self, agent: str) -> Any:
        """为一次 Agent 装配创建独立内容端口；注册完成前不具备读取身份。"""
        from ghrah.ability.local_content import LocalGrantedContentProvider

        validate_agent_id(agent)
        provider = LocalGrantedContentProvider(
            self._store,
            agent,
            mcp_service=(
                self._mcp_deployment.for_agent(agent) if self._mcp_deployment is not None else None
            ),
        )
        if self._mcp_deployment is not None:
            self._content_services.setdefault(agent, []).append(provider)
        return provider

    async def materialize_stored(
        self, *, agent: str, resolved: ResolvedAgent
    ) -> StartupMaterialization:
        """仅从管理员维护的权威授权和工具选择恢复，不执行启动策略写回。"""
        validate_agent_id(agent)
        directory = await self._directory_provider(agent) if self._directory_provider else None
        control, requested = self._split(self._source.definitions(), resolved.abilities)
        instances = []
        desired = {}
        for record in await self._store.grants(self._actor, agent):
            instances.append(await self._stored_instance(record))
            desired[record.alias] = stored_facts(
                list(record.members), list(record.content), record.axes
            )
        member_types = self._member_types(instances)
        bindings = tuple(
            StartupToolBinding(
                tool.alias,
                tool.member,
                tool.name,
                member_types.get(tool.alias, {}).get(tool.member, "operation"),
            )
            for tool in await self._store.tool_bindings(self._actor, agent)
        )
        sources = {instance.alias: requested.get(instance.package, {}) for instance in instances}
        abilities = self._instantiate(
            agent,
            control,
            instances,
            desired,
            bindings,
            sources,
            agent_name=resolved.config.name,
            directory=directory,
        )
        abilities.directory = directory
        abilities.ability_content = self.content_provider(agent)
        from ghrah.ability.surface.runtime import RunScriptTool, ToolSurfaceRuntime

        surface = ToolSurfaceRuntime(
            store=self._store,
            source=self._source,
            agent=agent,
            table=abilities,
            config=resolved.surface,
            thresholds=self._surface_thresholds,
            search_limit=self._surface_search_limit,
            loaded_limit=self._surface_loaded_limit,
            bound=self._bound_names(resolved),
            on_bound_change=self._bound_writer(agent),
            member_snapshot=self._member_snapshot(agent),
            scripts_enabled=self._permission_authority != "v2",
            directory=directory,
            ceiling=deployment_roots(self._workspace_root, self._filesystem_roots),
            build_online_query=self._build_online_query,
        )
        abilities.tool_surface = surface
        if surface.scripts_enabled:
            abilities.append(RunScriptTool(surface))
        self._surface_services.setdefault(agent, []).append(surface)
        return StartupMaterialization(
            abilities, bindings, await self._store.agent_revision(self._actor, agent), (), ()
        )

    async def materialize(self, *, agent: str, resolved: ResolvedAgent) -> StartupMaterialization:
        """执行一次启动物化。

        Args:
            agent: 正在启动的稳定 Agent ID。
            resolved: 已解析的 Agent（模板成员与控制成员）。

        Returns:
            工具实例、选定映射与核定摘要。

        Raises:
            StartupGrantError: 包实例无法登记、策略与模板无法对齐，或没有
                任何可用工具时失败，不回退到模板自动授予。
        """
        validate_agent_id(agent)
        directory = await self._directory_provider(agent) if self._directory_provider else None
        catalog = self._source.definitions()
        control, containers = self._split(catalog, resolved.abilities)
        deployment_packages = set(containers) | {"ghrah.core"}
        rules = self._policy.for_agent(agent) if self._policy is not None else ()
        if self._policy is not None:
            # 内容包可以没有 Operation，因而不会出现在模板的工具 ref 中。
            # 只准备部署策略显式引用的包；登记版本本身不产生授予。
            for rule in rules:
                if rule.package not in {
                    definition.identity.full_name for definition in catalog.values()
                }:
                    raise StartupGrantError(f"策略引用了未解析的包：{rule.package}")
                containers.setdefault(rule.package, {})
        else:
            # 无启动策略时也保留迁移等来源的内容包，管理员新增包单独按已选版本恢复。
            await self._store.ensure_agent(self._actor, agent)
            records = await self._store.grants(self._actor, agent)
            content_instances = {
                record.instance_id
                for record in records
                if record.content and record.source != "admin"
            }
            for definition in catalog.values():
                package = definition.identity.full_name
                if _instance_id(package) in content_instances:
                    containers.setdefault(package, {})
        registered: dict[str, GrantInstance] = {}
        sources: dict[str, dict[str, ResolvedAbility]] = {}
        # 无策略存量模式没有模板可重算，既有关系行就是唯一重建源：实例版本/
        # 根变化时不能撤销其它 Agent 的授予，否则它们既无法继续使用，也无法
        # 在下次启动时重建（登记发生在读存量事实之前）。
        invalidate_grants = self._policy is not None
        for package, members in sorted(containers.items()):
            instance, _ = await self._register(
                catalog, package, set(members), invalidate_grants=invalidate_grants
            )
            if instance.alias in registered:
                raise StartupGrantError(f"能力包局部别名冲突：{instance.alias}")
            registered[instance.alias] = instance
            sources[instance.alias] = members
        core = next((item for item in registered.values() if item.package == "ghrah.core"), None)
        if core is None:
            core, _ = await self._register(
                catalog, "ghrah.core", set(), invalidate_grants=invalidate_grants
            )
            if core.alias in registered:
                raise StartupGrantError("内置 core 系统包与已有能力包局部别名冲突")
        revision = await self._store.ensure_agent(self._actor, agent)
        records = await self._store.grants(self._actor, agent)
        admin_facts: dict[str, GrantFacts] = {}
        # 已有启动授权的包继续按原方式核定。模板提到但已被策略裁空的包仍可新增授权。
        if self._policy is None or self._policy.mode == "merge":
            admin_records = [record for record in records if record.source == "admin"]
            if admin_records and self._policy is not None:
                baseline = self._desired(
                    list(registered.values()),
                    {alias: set(members) for alias, members in sources.items()},
                    agent,
                    {},
                )
                deployment_packages = {"ghrah.core"} | {
                    registered[alias].package for alias in baseline
                }
            for record in admin_records:
                instance = await self._stored_instance(record)
                if instance.package in deployment_packages:
                    continue
                existing = registered.get(instance.alias)
                if (existing is not None and existing.instance_id != instance.instance_id) or (
                    instance.alias == core.alias
                ):
                    raise StartupGrantError(f"能力包局部别名冲突：{instance.alias}")
                # 核定规则按包身份命中管理员保存的别名。
                policy_alias = next(
                    (
                        item.alias
                        for item in registered.values()
                        if item.package == instance.package
                    ),
                    None,
                )
                if policy_alias is not None and policy_alias != instance.alias:
                    if policy_alias in admin_facts:
                        raise StartupGrantError(f"同一包出现多个授权别名：{instance.package}")
                    del registered[policy_alias]
                    sources[instance.alias] = sources.pop(policy_alias)
                registered[instance.alias] = instance
                admin_facts[instance.alias] = stored_facts(
                    list(record.members), list(record.content), record.axes
                )
        instances = list(registered.values())
        if not instances:
            raise StartupGrantError(
                f"spawn '{agent}' 没有任何能力包成员——builtin 模式不能只靠"
                "循环控制成员启动；请在 manifest 中声明能力包 ref"
            )
        template = {alias: set(members) for alias, members in sources.items()}
        if self._policy is None:
            # 未配置策略的存量模式：只认已写入关系库的既有事实（一次性迁移或
            # 管理员写入），启动不自动扩权也不撤销；没有事实即不授予、启动失败。
            desired = self._existing_desired(records, instances)
            if not desired:
                raise StartupGrantError(
                    f"spawn '{agent}' 未配置启动授权策略且没有存量授权事实——"
                    "不授予任何能力；请配置启动策略，或对已部署 Agent 执行一次性迁移"
                )
        else:
            desired = self._desired(instances, template, agent, admin_facts)
            if not desired:
                raise StartupGrantError(
                    f"spawn '{agent}' 的启动授权为空——策略与模板没有授予任何成员；"
                    "请检查授权策略或 manifest 模板"
                )
        for alias in admin_facts.keys() & desired.keys():
            instance = registered[alias]
            if self._source.capture_package(instance.package).digest != instance.version_digest:
                raise StartupGrantError(f"管理员授权的包版本不可用：{instance.package}")
        # 系统元工具只在普通授权已成立之后加入；不能让空策略靠元工具启动。
        if core.alias not in registered:
            instances.append(core)
        facts = desired.get(core.alias, GrantFacts())
        revoked = set()
        for rule in rules:
            if rule.package == "ghrah.core" and rule.effect == "revoke":
                revoked.update(META_TOOL_NAMES if rule.member is None else {rule.operation})
        for member in sorted(META_TOOL_NAMES - revoked):
            if member not in facts.members:
                facts = facts.with_member(member)
        if not facts.empty:
            desired[core.alias] = facts
        try:
            result = await apply_grants(
                self._store,
                self._actor,
                agent,
                desired,
                instances=instances,
                policy_digest=self._policy.digest if self._policy is not None else None,
                retain_existing_roots=directory is not None,
                expected_revision=revision,
                admin_facts=admin_facts,
            )
        except AccessError as error:
            raise StartupGrantError(f"启动授权写入失败：{error.code}") from error
        grants = {record.alias: record for record in await self._store.grants(self._actor, agent)}
        instances = [
            replace(
                instance,
                allowed_roots=grants[instance.alias].roots,
                shell_write_roots=grants[instance.alias].shell_write_roots,
                grant_revision=grants[instance.alias].revision,
            )
            if instance.alias in grants
            else instance
            for instance in instances
        ]
        online_query_aliases = {
            alias for alias in admin_facts if registered[alias].instance_id == ONLINE_QUERY_INSTANCE
        }
        bindings, revision = await self._bind(
            agent,
            desired,
            result.revision,
            member_types=self._member_types(instances),
            online_query_aliases=online_query_aliases,
        )
        run = ""
        abilities = self._instantiate(
            agent,
            control,
            instances,
            desired,
            tuple(
                binding
                for binding in bindings
                if not (
                    binding.alias in online_query_aliases and binding.member == ONLINE_QUERY_TOOL
                )
            ),
            sources,
            run=run,
            agent_name=resolved.config.name,
            directory=directory,
        )
        abilities.directory = directory
        abilities.ability_content = self.content_provider(agent)
        from ghrah.ability.surface.runtime import RunScriptTool, ToolSurfaceRuntime

        surface = ToolSurfaceRuntime(
            store=self._store,
            source=self._source,
            agent=agent,
            table=abilities,
            config=resolved.surface,
            thresholds=self._surface_thresholds,
            search_limit=self._surface_search_limit,
            loaded_limit=self._surface_loaded_limit,
            bound=self._bound_names(resolved),
            on_bound_change=self._bound_writer(agent),
            member_snapshot=self._member_snapshot(agent),
            scripts_enabled=self._permission_authority != "v2",
            directory=directory,
            ceiling=deployment_roots(self._workspace_root, self._filesystem_roots),
            build_online_query=self._build_online_query,
        )
        abilities.tool_surface = surface
        if surface.scripts_enabled:
            abilities.append(RunScriptTool(surface))
        self._surface_services.setdefault(agent, []).append(surface)
        return StartupMaterialization(
            abilities=abilities,
            tools=bindings,
            revision=revision,
            granted=result.granted,
            revoked=result.revoked,
        )

    def working_directory_for(self, agent: str, run: str) -> WorkingDirectory | None:
        """读取受信运行代次绑定的目录。"""
        binding = self._directories.get(agent)
        return binding[1] if binding is not None and binding[0] == run else None

    async def effective_path_roots(self, agent: str, table: AuthorizedToolTable) -> list[str]:
        """读取当前运行中仍可用的路径工具的有效授权根。"""
        directory = table.directory
        run = table.bound_run
        if directory is None or directory.path is None or not run or not table.path_tools:
            return []
        try:
            view = await self._store.view(AccessIdentity(self._store.scope_id, agent, run), agent)
        except AccessError:
            return []
        if view.run_id != run:
            return []

        nodes = {node.alias: node for node in view.abilities}
        roots: set[str] = set()
        for entry in project_grants(view):
            bound = table.path_tools.get(entry.tool_name)
            if not entry.available or bound is None:
                continue
            member, startup_roots = bound
            node = nodes[entry.package]
            if member == MemberReference(
                instance_id=node.instance_id,
                alias=node.alias,
                member=entry.member.member,
                version_digest=node.version_digest,
            ):
                roots.update(intersect_roots(tuple(node.allowed_roots), startup_roots))

        visible_roots: list[str] = []
        for root in sorted(roots):
            try:
                await directory.verify((Path(root),))
            except WorkingDirectoryError:
                continue
            visible_roots.append(root)
        return visible_roots if self.working_directory_for(agent, run) is directory else []

    async def bind_run(
        self, agent: str, materialization: StartupMaterialization | AuthorizedToolTable
    ) -> None:
        """把当前受信 run 绑定到本次物化的投影工具上。

        启动核定发生在 Agent 注册之前，那时读不到运行实例；注册完成后由装配
        方调用本方法补齐 run。读不到当前运行代次时明确失败，不借用名称或
        旧运行的身份；注册方负责回收本次新建的执行实例。

        Args:
            agent: 已注册的稳定 Agent ID。
            materialization: 本次启动物化结果或授权工具表。
        """
        try:
            run = self._store.current_run(agent)
        except AccessError as error:
            raise StartupGrantError(f"Agent {agent} has no trusted run to bind") from error
        materialization.bind_run(run)
        table = (
            materialization.abilities
            if isinstance(materialization, StartupMaterialization)
            else materialization
        )
        if table.directory is not None:
            self._directories[agent] = (run, table.directory)
        logger.info("builtin spawn: agent %s 绑定受信 run=%s", agent, run)

    def tool_table_projector(self, agent: str, materialization: StartupMaterialization) -> Any:
        """返回“按关系库当前授予重算模型可见工具名”的投影器。

        工具表是关系库的派生投影，必须能从权威重建：调用方每轮取一次可见
        工具名，撤销在下一轮就从模型视野消失，无需重启 Agent。只保留本次
        物化实际实例化过且仍可用的工具——没有实例的成员即使后来被授予也不能
        凭空出现。投影固定使用本次装配绑定的 run，旧装配不能借用新 run。

        Args:
            agent: 稳定 Agent ID。
            materialization: 本次启动物化结果（提供已实例化工具集合）。

        Returns:
            无参异步投影器，返回当前可见的工具名元组；无法确认时返回空元组。
        """
        store = self._store
        ready = {
            (ability.name, reference.instance_id, reference.alias, reference.member)
            for ability in materialization.abilities
            if (reference := getattr(ability, "member_reference", None)) is not None
        }

        def backend_available(entry: SurfaceEntry) -> bool:
            return (
                entry.tool_name,
                entry.member.instance_id,
                entry.package,
                entry.member.member,
            ) in ready

        async def projected_tools() -> tuple[str, ...]:
            run = materialization.abilities.bound_run
            if not run:
                return ()
            try:
                entries = await project_surface(
                    agent,
                    run,
                    store=store,
                    backend_available=backend_available,
                )
            except AccessError:
                return ()
            return tuple(entry.tool_name for entry in entries)

        return projected_tools

    @staticmethod
    def _bound_names(resolved: Any) -> set[str] | None:
        """从解析结果取"应常驻上下文"的成员全名。

        ``None`` 表示调用方没有提供成员轴（旧路径/无轴装配）：工具面按
        "全部可见成员都常驻"处理，保持既有行为。
        """
        axes = getattr(resolved, "member_axes", None)
        if not axes:
            return None
        return {name for name, item in axes.items() if getattr(item, "bind", True)}

    def _bound_writer(self, agent: str) -> Any:
        """绑定变更的持久化回调；未接线实例快照时返回 ``None``。"""
        state = self._binding_state
        if state is None:
            return None

        async def write(bound: frozenset[str]) -> None:
            await state.save(agent, bound)

        return write

    def _member_snapshot(self, agent: str) -> Any:
        """实例快照成员的只读回调；未接线实例快照时返回 ``None``。

        工具面（``search_tools``）用它读取成员轴（``axes.visible`` /
        ``axes.bind``）。未接线时保持 ``None``，由工具面显式返回原因，不在
        这里伪造默认轴。
        """
        state = self._binding_state
        if state is None:
            return None

        async def read() -> Any:
            return await state.members(agent)

        return read

    def _split(
        self, catalog: Any, resolved: list[ResolvedAbility]
    ) -> tuple[list[ResolvedAbility], dict[str, dict[str, ResolvedAbility]]]:
        """把模板成员分成循环控制与能力包成员（保留模板声明供权限合并）。"""
        control: list[ResolvedAbility] = []
        containers: dict[str, dict[str, ResolvedAbility]] = {}
        for item in resolved:
            handler = item.implementation.handler or ""
            if handler in CONTROL_HANDLERS and item.ability_name.startswith("ghrah.core."):
                control.append(item)
                continue
            package = self._package_of(catalog, item)
            containers.setdefault(package, {})[handler] = item
        return control, containers

    @staticmethod
    def _package_of(catalog: Any, item: ResolvedAbility) -> str:
        """由成员全名定位所属包身份（``ghrah.fs.read_file`` → ``ghrah.fs``）。"""
        for definition in catalog.values():
            package = definition.identity.full_name
            if item.ability_name.rpartition(".")[0] == package:
                return package
        raise StartupGrantError(f"成员 {item.ability_name} 不属于任何已解析能力包")

    async def _register(
        self,
        catalog: Any,
        package: str,
        members: set[str],
        *,
        invalidate_grants: bool = True,
    ) -> tuple[GrantInstance, AbilityVersion]:
        """捕获并登记包实例，返回启动核定所需的实例事实。

        模板只提供身份；版本、内容与成员定义以捕获结果为准，之后核定只读
        这些已提交事实。同一版本重复提交是幂等的。登记路径与迁移 bootstrap
        共用 :func:`register_package_instance`，不存在第二条写版本/实例的路。

        Args:
            catalog: 能力定义目录面。
            package: 包身份全名。
            members: 本次需要的成员键集合。
            invalidate_grants: 版本/根变化时是否撤销其它 Agent 的既有授予；
                无启动策略的存量模式必须传 False（否则唯一重建源会被删）。
        """
        registered = await register_package_instance(
            store=self._store,
            actor=self._actor,
            catalog=catalog,
            package=package,
            members=members,
            workspace_root=self._workspace_root,
            source=self._source,
            filesystem_roots=self._filesystem_roots,
            invalidate_grants=invalidate_grants,
            retain_existing_roots=self._directory_provider is not None,
        )
        return registered.instance, registered.version

    async def _stored_instance(self, record: GrantRecord) -> GrantInstance:
        """读取授权所指向的已选版本与允许根。"""
        instance = await self._store.instance(record.instance_id)
        definition = AbilityDefinition.model_validate(instance["definition"])
        return GrantInstance(
            alias=record.alias,
            package=definition.identity.full_name,
            instance_id=record.instance_id,
            version_digest=instance["digest"],
            definition=definition.model_dump(mode="json"),
            allowed_roots=record.roots,
            shell_write_roots=record.shell_write_roots,
            grant_revision=record.revision,
        )

    def _desired(
        self,
        instances: list[GrantInstance],
        template: dict[str, set[str]],
        agent: str,
        admin_facts: dict[str, GrantFacts],
    ) -> dict[str, GrantFacts]:
        """执行模板 + 策略折算；失败即失败，不回退模板自动授予。"""
        try:
            return desired_grants(
                instances=instances,
                template=template,
                policy=self._policy,
                agent=agent,
                admin_facts=admin_facts,
            )
        except GrantReconcileError as error:
            raise StartupGrantError(str(error)) from error

    @staticmethod
    def _existing_desired(
        records: list[GrantRecord], instances: list[GrantInstance]
    ) -> dict[str, GrantFacts]:
        """未配置策略时的存量事实：只取关系库已有事实，不读模板、不自动扩权。

        迁移 bootstrap 与管理员写入写进关系库的获授，是这些 Agent 继续启动的
        依据；本次启动只把它作为目标事实原样保留（撤销后不会复活：事实已不在
        库里）。目标包集合包含模板和管理员新增的包。

        Args:
            records: 当前关系库授予记录。
            instances: 本次登记的实例事实（含新版本定义）。

        Returns:
            按 alias 排序的目标授予事实。

        Note:
            版本升级可能删除成员：存量事实里的成员先按**本次登记的实例定义**
            过滤，避免把已不存在的成员写回关系库（``write_grant`` 判
            ``invalid_change``）或在物化时取不到成员定义。
        """
        available = {
            instance.alias: set(instance.definition["operations"]) for instance in instances
        }
        desired: dict[str, GrantFacts] = {}
        for record in records:
            if record.alias not in available:
                continue
            members = [member for member in record.members if member in available[record.alias]]
            facts = stored_facts(members, list(record.content), record.axes)
            if not facts.empty:
                desired[record.alias] = facts
        return dict(sorted(desired.items()))

    @staticmethod
    def _member_types(instances: Iterable[GrantInstance]) -> dict[str, dict[str, str]]:
        """从已登记实例定义推导 ``alias -> member -> type``。

        类型事实来自定义面（``operation.mcp`` 即 mcp 成员），不在执行期猜；
        只用于工具投影与分派，不写回任何权威。
        """
        result: dict[str, dict[str, str]] = {}
        for instance in instances:
            operations = instance.definition.get("operations") or {}
            result[instance.alias] = {
                key: "mcp" if isinstance(operation, dict) and operation.get("mcp") else "operation"
                for key, operation in operations.items()
            }
        return result

    async def _bind(
        self,
        agent: str,
        desired: dict[str, GrantFacts],
        revision: int,
        *,
        member_types: dict[str, dict[str, str]] | None = None,
        online_query_aliases: set[str] | None = None,
    ) -> tuple[tuple[StartupToolBinding, ...], int]:
        """按唯一命名规则选定工具并清理陈旧选择。"""
        pairs = [(alias, key) for alias, facts in desired.items() for key in sorted(facts.members)]
        if online_query_aliases:
            selected = {
                tool.alias
                for tool in await self._store.tool_bindings(self._actor, agent)
                if tool.member == ONLINE_QUERY_TOOL and tool.name == ONLINE_QUERY_TOOL
            }
            pairs = [
                (alias, key)
                for alias, key in pairs
                if key != ONLINE_QUERY_TOOL
                or alias not in online_query_aliases
                or alias in selected
            ]
        if any(key in META_TOOL_NAMES and alias != "core" for alias, key in pairs):
            raise StartupGrantError("只有内置 core 包可以装配元工具保留名")
        kinds = member_types or {}
        bindings = tuple(
            StartupToolBinding(
                item.package,
                item.member,
                item.tool_name,
                kinds.get(item.package, {}).get(item.member, "operation"),
            )
            for item in assign_tool_names(pairs, allow_reserved=META_TOOL_NAMES)
        )
        wanted = {binding.tool_name for binding in bindings}
        for stale in sorted(set(await self._store.tool_names(self._actor, agent)) - wanted):
            revision = await self._store.write_unbind_tool(
                self._actor,
                agent,
                UnbindToolRequest(tool_name=stale, expected_revision=revision),
            )
        for binding in bindings:
            revision = await self._store.write_bind_tool(
                self._actor,
                agent,
                BindToolRequest(
                    alias=binding.alias,
                    member=binding.member,
                    tool_name=binding.tool_name,
                    expected_revision=revision,
                ),
            )
        return bindings, revision

    async def _build_online_query(self, fence: MemberFence) -> ProjectedAbility:
        """按当前已授权的只读查询成员构造当前运行的执行器。"""
        row = await self._store.instance(fence.instance_id)
        if (
            row["digest"] != fence.version_digest
            or row["revision"] != fence.instance_revision
            or self._source.capture_package(ONLINE_QUERY_PACKAGE).digest != fence.version_digest
        ):
            raise AccessError("unavailable", "version_changed")
        ability = self._instantiate(
            fence.agent_id,
            [],
            [
                GrantInstance(
                    alias=fence.alias,
                    package=ONLINE_QUERY_PACKAGE,
                    instance_id=fence.instance_id,
                    version_digest=fence.version_digest,
                    definition=row["definition"],
                )
            ],
            {fence.alias: stored_facts([fence.member], [], {})},
            (StartupToolBinding(fence.alias, fence.member, fence.tool_name),),
            {},
            run=fence.run_id,
            fence=fence,
        )[0]
        return ability

    def _instantiate(
        self,
        agent: str,
        control: list[ResolvedAbility],
        instances: list[GrantInstance],
        desired: dict[str, GrantFacts],
        bindings: tuple[StartupToolBinding, ...],
        sources: dict[str, dict[str, ResolvedAbility]],
        *,
        run: str = "",
        agent_name: str = "",
        directory: WorkingDirectory | None = None,
        fence: MemberFence | None = None,
    ) -> AuthorizedToolTable:
        """把选定成员实例化成工具，并把固定 schema、权限范围与接纳绑到包装层。"""
        definitions = {instance.alias: instance for instance in instances}
        authority = self._permission_authority
        base = (
            self._workspace_root
            if directory is None
            else (str(directory.path) if directory.path is not None else None)
        )
        ceiling = deployment_roots(self._workspace_root, self._filesystem_roots)
        control_tools = instantiate_resolved_abilities(
            control,
            workspace_root=base,
            auto_approve_abilities=self._auto_approve_abilities,
            require_approval_by_default=self._require_approval_by_default,
            command_runner=self._command_runner,
            safe_extra_commands=self._safe_extra_commands,
            safe_extra_sub_commands=self._safe_extra_sub_commands,
            shell_cwd_provider=self._shell_cwd_provider,
            shell_allow_lookup=self._shell_allow_lookup,
            permission_hooks=authority != "v2",
        )
        abilities = AuthorizedToolTable(control_tools)

        async def load_policy():
            return await self._store.permission_policy(self._actor, agent)

        policy_provider = PermissionPolicyProvider(load_policy)
        for binding in bindings:
            instance = definitions[binding.alias]
            address = f"operations/{binding.member}"
            visible, available = desired[binding.alias].axes[address]
            if not (visible and available):
                continue
            operation = instance.definition["operations"][binding.member]
            template = sources.get(binding.alias, {}).get(binding.member)
            resolved = self._resolved_operation(instance.package, binding.member)
            scope = resolve_effective_permission(
                resolved.permissions,
                template.requested_permissions if template is not None else None,
                workspace_root=self._workspace_root,
            )
            fields = file_member_paths(instance.definition, binding.member)
            builtin_shell = (
                binding.member == "execute_command" and resolved.implementation.type == "builtin"
            )
            confined_shell = builtin_shell and isinstance(self._command_runner, ConfinedShellRunner)
            if confined_shell or (fields and directory is not None):
                scope = with_working_roots(scope, instance.allowed_roots, ceiling)
            elif fields:
                scope = replace(scope, sandbox_roots=instance.allowed_roots)
            preparer = None
            if fields and directory is not None:
                preparer = partial(
                    prepare_working_paths,
                    directory,
                    fields=fields,
                    schema=operation["input_schema"],
                    ceiling=ceiling,
                    shell=binding.member == "execute_command",
                )
            if resolved.implementation.type == "python":
                package_provider = self._source.packages
                if package_provider is None:
                    raise StartupGrantError("安装包 Provider 未接线")
                inner = package_provider.create_operation(
                    instance.package,
                    binding.member,
                    instance.version_digest,
                    scope=scope,
                    workspace_root=base,
                )
                required = [
                    name
                    for name in ("fs_write", "shell_access", "net_access")
                    if getattr(resolved.permissions, name)
                ]
                if authority != "v2":
                    if any(not getattr(scope, name) for name in required):
                        inner = PermissionDeniedAbility(
                            inner, "Permission denied by effective scope"
                        )
                    if (
                        scope.require_hitl
                        and resolved.ability_name not in self._auto_approve_abilities
                    ):
                        inner = HITLRequiredAbility(
                            inner,
                            ability_name=binding.member,
                            reason="Operation requires HITL approval",
                        )
                built = [inner]
            else:
                built = instantiate_resolved_abilities(
                    [resolved],
                    workspace_root=base,
                    auto_approve_abilities=self._auto_approve_abilities,
                    require_approval_by_default=self._require_approval_by_default,
                    command_runner=self._command_runner,
                    safe_extra_commands=self._safe_extra_commands,
                    safe_extra_sub_commands=self._safe_extra_sub_commands,
                    permission_scopes={resolved.ability_name: scope},
                    shell_cwd_provider=self._shell_cwd_provider,
                    shell_allow_lookup=self._shell_allow_lookup,
                    shell_write_roots=instance.shell_write_roots if confined_shell else (),
                    permission_hooks=authority != "v2",
                )
            if not built:
                raise StartupGrantError(
                    f"成员 {binding.alias}/{binding.member} 无法实例化——builtin 来源不支持该后端"
                )
            if builtin_shell and instance.shell_write_roots and not confined_shell:
                built[0] = PermissionDeniedAbility(
                    built[0], "Shell write grants require a confined Shell backend"
                )
            reviewer = None
            if authority != "legacy":
                reviewer = PermissionReviewer(
                    definition=instance.definition,
                    member=binding.member,
                    member_type=binding.member_type,
                    facts=replace(
                        self._permission_facts(
                            instance, binding.member, resolved, scope, base, ceiling
                        ),
                        confined_shell=bool(
                            authority == "v2" and confined_shell and instance.shell_write_roots
                        ),
                    ),
                    provider=policy_provider,
                    enforce=authority == "v2",
                    shell_allow_lookup=self._shell_allow_lookup,
                )
            member_reference = MemberReference(
                instance_id=instance.instance_id,
                alias=binding.alias,
                member=binding.member,
                version_digest=instance.version_digest,
            )
            if fields and directory is not None and scope.sandbox_roots:
                abilities.path_tools[binding.tool_name] = (member_reference, scope.sandbox_roots)
            abilities.append(
                ProjectedAbility(
                    built[0],
                    tool_name=binding.tool_name,
                    member=binding.member,
                    member_type=binding.member_type,
                    member_reference=member_reference,
                    identity=InvocationIdentity(
                        project_id=self._store.scope_id,
                        agent=agent,
                        run=run,
                        agent_name=agent_name,
                    ),
                    tool_schema={
                        "type": "function",
                        "function": {
                            "name": binding.tool_name,
                            "description": operation["description"],
                            "parameters": operation["input_schema"],
                        },
                    },
                    admission=self._admission(
                        agent,
                        binding,
                        instance.version_digest,
                        expected_shell_grant=ShellGrant(
                            instance.instance_id,
                            instance.grant_revision,
                            instance.allowed_roots,
                            instance.shell_write_roots,
                        )
                        if confined_shell
                        else None,
                        unconfined_shell=builtin_shell and not confined_shell,
                        fence=fence,
                    ),
                    current_run=lambda agent=agent: self._store.current_run(agent),
                    input_model=(
                        getattr(
                            import_module(
                                f"ghrah.ability.builtin.{instance.package.rsplit('.', 1)[-1]}"
                                f".operations.{binding.member}"
                            ),
                            "Input",
                            None,
                        )
                        if resolved.implementation.type == "builtin"
                        else None
                    ),
                    permission_reviewer=reviewer,
                    directory_preparer=preparer,
                )
            )
        return abilities

    def _permission_facts(
        self,
        instance: GrantInstance,
        member: str,
        resolved: ResolvedAbility,
        scope: Any,
        base: str | None,
        ceiling: tuple[str, ...],
    ) -> PermissionFacts:
        """按当前权威构造成员事实：包络、授予根、交集与声明范围。"""
        handler = resolved.implementation.handler or member
        return permission_facts(
            instance.definition,
            member,
            resolved.permissions,
            scope,
            grant=tuple(instance.allowed_roots),
            workspace_root=base,
            filesystem_roots=ceiling,
            auto_approved=handler in self._auto_approve_abilities,
            require_approval_by_default=self._require_approval_by_default,
            safe_extra_commands=self._safe_extra_commands,
            safe_extra_sub_commands=self._safe_extra_sub_commands,
        )

    def _admission(
        self,
        agent: str,
        binding: StartupToolBinding,
        version_digest: str,
        *,
        expected_shell_grant: ShellGrant | None = None,
        unconfined_shell: bool = False,
        fence: MemberFence | None = None,
    ) -> Any:
        """按启动时固定的成员、版本与受信 run 在当前关系中复核。

        执行实现绑定在启动时的 ``_inner``，因此接纳不能只看同名工具当前指向
        哪个成员：期望的别名、成员与版本必须一并比对，否则管理端把工具改绑
        到别的成员后，旧实现仍会按新绑定被放行。

        受信 run 同理：调用对象带着装配时绑定的 run，接纳用它作为关系库身份，
        并要求它与当前 run 一致。运行代次变化后，旧工具对象不能借用新 run
        继续执行。
        """
        store = self._store

        async def admit(call: OperationCall) -> str | None:
            if call.member.alias != binding.alias or call.member.member != binding.member:
                return _denial(binding, "access_denied")
            if self._mcp_deployment is not None:
                await self._mcp_deployment.refresh_agent(agent, call.identity.run)
            try:
                current_run = store.current_run(agent)
            except AccessError:
                return _denial(binding, "access_denied")
            bound_run = call.identity.run
            if not bound_run or bound_run != current_run:
                return _denial(binding, "stale_invocation")
            actor = AccessIdentity(store.scope_id, agent, current_run)
            try:
                if fence is not None:
                    await store.admit(actor, fence, dict(call.arguments))
                    return None
                basis = await store.admit_tool(
                    actor,
                    agent,
                    binding.tool_name,
                    dict(call.arguments),
                    expected_alias=binding.alias,
                    expected_member=binding.member,
                    expected_shell_grant=expected_shell_grant,
                    shell_authorization=call.shell_authorization,
                    unconfined_shell=unconfined_shell,
                )
            except AccessError as error:
                return _denial(binding, error.code, getattr(error, "reason", None))
            if version_digest and not basis.startswith(f"{version_digest}:"):
                return _denial(binding, "access_denied", "version_changed")
            return None

        return admit

    def _resolved_operation(self, package: str, member: str) -> ResolvedAbility:
        """按成员全名取回内置视图，构造与模板同形的已解析能力。"""
        view = self._source.load_ability(f"{package}.{member}")
        return ResolvedAbility(
            ability_name=view.full_name,
            tool_schema=view.tool,
            permissions=view.metadata.permissions,
            implementation=view.implementation,
            hooks=view.hooks,
        )


def _denial(binding: StartupToolBinding, code: str, reason: str | None = None) -> str:
    """把接纳拒绝翻译成模型可读的错误；不泄露内部修订号。

    ``code`` 是协议闭集里的拒绝码；``reason`` 是进程内诊断原因，用来把
    「未授予 / 版本已变 / 参数越界」拆成不同文案——此前它们共用一句话，
    排障时无法区分「权限被撤」与「路径越界」。

    Args:
        binding: 启动时固定的工具绑定。
        code: 协议错误码。
        reason: 进程内诊断原因（可选）。

    Returns:
        模型可读的拒绝说明。
    """
    target = f"{binding.alias}/{binding.member}"
    prefix = f"Access denied for tool '{binding.tool_name}' ({target}): "
    if reason == "version_changed":
        return (
            prefix
            + "it belongs to an earlier version of its ability package; restart this Agent so "
            "its tools are rebuilt from the current version"
        )
    if reason == "shell_backend_required":
        return prefix + "Shell write grants require a confined Shell backend"
    if reason == "shell_policy_changed":
        return prefix + "the Shell policy changed; submit the command again"
    if reason == "shell_grant_changed":
        return prefix + "the Shell grant changed; restart this Agent to apply the current roots"
    if reason in {"tool_revoked", "grant_revoked"}:
        return (
            prefix
            + "its ability grant or tool binding was revoked or invalidated (for example by a "
            "package upgrade); re-grant it or restart this Agent"
        )
    if reason == "arguments_out_of_scope":
        return (
            prefix
            + "a path argument is outside its granted roots; the granted roots may be narrower "
            "than the deployment's filesystem roots"
        )
    if code == "access_denied":
        return (
            prefix
            + "the member is not currently granted, or the arguments are outside the granted scope"
        )
    if code == "invalid_change":
        return (
            f"Invalid arguments for tool '{binding.tool_name}' ({target}): a required "
            "resource argument is missing or malformed"
        )
    if code == "stale_invocation":
        return (
            f"Tool '{binding.tool_name}' ({target}) belongs to an earlier run of this Agent; "
            "start a new run or re-request the tool before calling it again"
        )
    if code == "unavailable":
        return (
            f"Tool '{binding.tool_name}' ({target}) is not available: the backend is not "
            "supported by the admission layer"
        )
    return f"Tool '{binding.tool_name}' ({target}) could not be admitted: {code}"


def _instance_id(package: str) -> str:
    """包身份 → 实例标识：点分身份不能直接做关系库实例键。"""
    return TypeAdapter(TreeId).validate_python(package.replace(".", "-"))
