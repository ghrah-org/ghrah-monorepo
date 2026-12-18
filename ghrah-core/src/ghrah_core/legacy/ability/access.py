"""按 Agent 的实例成员池核定授权、工具别名并在执行前重新检查。"""

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from uuid import uuid4

from ghrah_core.legacy.ability.binding_policy import (
    binding_snapshot,
    indexed_bindings,
    name_conflict,
    validate_alias,
)
from ghrah_core.legacy.ability.catalog import AbilityCatalog, require_member
from ghrah_core.legacy.ability.component_tools import ComponentTools
from ghrah_core.legacy.ability.execution.invocation import HostedTool, HostInvocation
from ghrah_core.legacy.ability.member_access import MemberAccessMixin
from ghrah_core.legacy.ability.member_access import same_member as _same_member
from ghrah_core.legacy.ability.member_bindings import (
    bound_member_ref,
    derived_aliases,
    effective_tools,
    is_member_bound,
    materialize_tools,
    member_label,
)
from ghrah_core.legacy.ability.records import (
    BoundTool,
    GrantDecision,
    JsonValue,
    ToolHandler,
    ToolOutcome,
    ToolRef,
    ToolSpec,
    encode_tool_json,
)
from ghrah_core.legacy.ability.system_entries import (
    SYSTEM_ENTRIES,
    generic_target,
    is_system_binding,
)
from ghrah_core.legacy.agents.entity.directory import AgentRun
from ghrah_core.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah_core.legacy.agents.entity.termination import TurnCompletion
from ghrah_core.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah_core.legacy.agents.service.directory import (
    require_agent,
    require_run,
)
from ghrah_core.legacy.agents.service.instance_store import (
    read_instance_members,
    write_instance_members,
)
from ghrah_core.legacy.agents.service.retirement import require_live_agent
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.persistence.database import transaction
from ghrah_core.legacy.validation import identifier


class AbilityAccess(MemberAccessMixin):
    """宿主只写实例成员池，Agent 的授权和工具名均从该池实时派生。"""

    def __init__(self, db: sqlite3.Connection, handlers: Mapping[ToolRef, ToolHandler]) -> None:
        self._db = db
        self._handlers = dict(handlers)
        self._package_handlers: dict[ToolRef, ToolHandler] = {}
        self._hosted: dict[ToolRef, HostedTool] = {}
        self._skills: set[ToolRef] = set()
        self._skill_documents: dict[ToolRef, str] = {}
        self._skill_scripts: dict[ToolRef, tuple[str, ...]] = {}
        self._conversations: frozenset[ToolRef] = frozenset()
        self._managed_declarations: frozenset[ToolRef] = frozenset()
        self._readonly: frozenset[ToolRef] = frozenset()
        self._effects: frozenset[ToolRef] = frozenset()
        self._actions: frozenset[ToolRef] = frozenset()
        self.catalog = AbilityCatalog(db)
        self.component_tools = ComponentTools(self.catalog)

    def replace_package_members(
        self,
        handlers: Mapping[ToolRef, ToolHandler],
        skills: Iterable[ToolRef],
        *,
        conversations: Iterable[ToolRef] = (),
        readonly: Iterable[ToolRef] = (),
        managed_effects: Iterable[ToolRef] = (),
        managed_declarations: Iterable[ToolRef] = (),
        hosted: Mapping[ToolRef, HostedTool] | None = None,
        skill_scripts: Mapping[ToolRef, tuple[str, ...]] | None = None,
        skill_documents: Mapping[ToolRef, str] | None = None,
        transactional_actions: Iterable[ToolRef] = (),
    ) -> None:
        """替换能力声明、执行器、已捕获技能及其正文。"""
        self._package_handlers = dict(handlers)
        self._hosted = dict(hosted or {})
        self._skills = set(skills)
        self._skill_documents = dict(skill_documents or {})
        self._skill_scripts = dict(skill_scripts or {})
        self._conversations = frozenset(conversations)
        self._readonly = frozenset(readonly) & handlers.keys()
        self._effects = frozenset(managed_effects) & handlers.keys()
        self._actions = frozenset(transactional_actions)
        self._managed_declarations = (
            frozenset(managed_declarations)
            | self._readonly
            | self._effects
            | self._actions
            | frozenset(self._hosted)
        )

    def managed_declarable(self, ref: ToolRef) -> bool:
        """报告该成员是否装配了可向模型声明的定义或可执行入口。"""
        known = ref in self._managed_declarations or self.component_tools.declares(ref)
        return known or self.executable(ref)

    def trusted_managed(self, ref: ToolRef) -> bool:
        """报告该成员是否由宿主装配了可信的执行入口。"""
        return (
            ref in self._readonly
            or ref in self._effects
            or ref in self._hosted
            or ref in self._actions
            or self.component_tools.online(ref)
            or self.executable(ref)
        )

    def trusted_managed_effect(self, ref: ToolRef) -> bool:
        """检查当前是否装配有独立提交边界的受管效果入口。"""
        return ref in self._effects or ref in self._actions

    def _handler(self, ref: ToolRef) -> ToolHandler | None:
        if self.conversation_available(ref) or self.component_tools.declares(ref):
            return None
        return self._package_handlers.get(ref) or self._handlers.get(ref)

    def explain(self, agent_id: str, ref: ToolRef) -> GrantDecision:
        """说明一个精确成员对 Agent 的有效权限，绑定即授权。"""
        require_agent(self._db, agent_id)
        entries = [entry for entry in self._raw_members(agent_id) if _same_member(entry, ref)]
        if not entries:
            require_member(self._db, ref)
            return GrantDecision(False, None)
        axes = [entry.get("axes") or {} for entry in entries]
        if any(axis.get("bind") is True for axis in axes):
            source = (
                "admin" if any(axis.get("grant_source") == "admin" for axis in axes) else "template"
            )
            return GrantDecision(True, source)
        if any(
            axis.get("grant_source") == "admin" and axis.get("admin_denied") is True
            for axis in axes
        ):
            return GrantDecision(False, "admin")
        return GrantDecision(False, None)

    def _admin_decision(self, agent_id: str, ref: ToolRef, allowed: bool) -> bool:
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            require_live_agent(db, agent_id)
            require_member(db, ref)
            members = read_instance_members(db, agent_id) or []
            entry = next((item for item in members if _same_member(item, ref)), None)
            if entry is None:
                if not allowed:
                    return False
                entry = self._new_entry(ref, src="admin")
                members.append(entry)
            axes = entry.setdefault("axes", {})
            changed = False
            if allowed:
                changed = axes.get("bind") is not True or axes.get("grant_source") != "admin"
                axes.update(visible=True, bind=True, grant_source="admin")
                axes.pop("admin_denied", None)
                if changed and not axes.get("tools"):
                    refs = self._tool_refs(members)
                    alias = derived_aliases(tuple(refs)).get(ref)
                    if alias is not None:
                        axes["tools"] = {alias: {"id": uuid4().hex, "default": True}}
            else:
                changed = axes.get("bind") is True or axes.get("admin_denied") is not True
                axes.update(bind=False, grant_source="admin", admin_denied=True)
                axes.pop("tools", None)
            if changed:
                write_instance_members(db, agent_id, members)
            return changed

    def grant(self, agent_id: str, ref: ToolRef) -> bool:
        """把成员加入绑定并登记为管理员授权。"""
        return self._admin_decision(agent_id, ref, True)

    def revoke(self, agent_id: str, ref: ToolRef) -> bool:
        """撤销绑定并移除该成员的工具别名。"""
        return self._admin_decision(agent_id, ref, False)

    def _tool_refs(self, entries: Iterable[dict]) -> list[ToolRef]:
        """列出参与工具名派生的绑定成员，不含会话、技能及系统入口。"""
        refs: list[ToolRef] = []
        for entry in entries:
            ref = bound_member_ref(entry)
            if ref in self._conversations or ref.member == "conversation":
                continue
            if ref in SYSTEM_ENTRIES or self.skill_available(ref):
                continue
            component = self.component_tools.version(ref.package, ref.version)
            if component and component.definition and ref.member in component.definition.skills:
                continue
            refs.append(ref)
        return refs

    def bindings(self, agent_id: str, ref: ToolRef) -> tuple[str, ...]:
        """列出该成员当前有效的工具名。"""
        require_agent(self._db, agent_id)
        entries = self._bound_entries(agent_id)
        refs = self._tool_refs(entries)
        for entry in entries:
            if bound_member_ref(entry) == ref:
                return tuple(sorted(effective_tools(agent_id, entry, refs)))
        return ()

    def executable(self, ref: ToolRef) -> bool:
        """报告旧运行入口是否为该成员装配执行器。"""
        return self._handler(ref) is not None

    def executor_registered(self, ref: ToolRef) -> bool:
        """报告该成员是否有已装配入口，包括受管组件的活动代次。"""
        return (
            self.executable(ref)
            or ref in self._hosted
            or ref in self._actions
            or self.component_tools.online(ref)
        )

    def skill_available(self, ref: ToolRef) -> bool:
        """判断当下宿主能否提供该版本的技能内容。"""
        return ref in self._skills

    def skill_scripts(self, ref: ToolRef) -> tuple[str, ...]:
        """读取部署已接纳的脚本键，脚本范围在轮次领取时固定。"""
        return self._skill_scripts.get(ref, ())

    def conversation_available(self, ref: ToolRef) -> bool:
        """报告宿主是否提供此纯文本回复能力。"""
        return ref in self._conversations

    def allows_conversation(self, run: AgentRun) -> bool:
        """核对本次运行是否绑定纯文本回复能力并已装配实现。"""
        require_run(self._db, run)
        entries = self._bound_entries(run.agent_id)
        self._validate_bound_entries(entries)
        return any(bound_member_ref(entry) in self._conversations for entry in entries)

    def granted_members(self, agent_id: str) -> tuple[ToolRef, ...]:
        """从绑定成员实时生成精确引用，缺失实现时显式失败。"""
        require_agent(self._db, agent_id)
        return self._validate_bound_entries(self._bound_entries(agent_id))

    def bound_skill_documents(self, agent_id: str) -> tuple[tuple[ToolRef, str], ...]:
        """读取全部已绑定技能的正文，缺实现或缺正文时显式失败。"""
        require_agent(self._db, agent_id)
        result: list[tuple[ToolRef, str]] = []
        for entry in self._bound_entries(agent_id):
            ref = bound_member_ref(entry)
            skill = self.skill_available(ref)
            if not skill:
                component = self.component_tools.version(ref.package, ref.version)
                skill = bool(
                    component and component.definition and ref.member in component.definition.skills
                )
            if not skill:
                continue
            problem = self.member_problem(ref)
            if problem is None and ref not in self._skill_documents:
                problem = "技能正文未装配"
            if problem is not None:
                raise CoreError(
                    "BOUND_MEMBER_MISSING",
                    f"绑定的能力成员缺失：{member_label(entry)}（{problem}）",
                )
            result.append((ref, self._skill_documents[ref]))
        return tuple(result)

    def apply_template_grants(self, agent_id: str, refs: Iterable[ToolRef]) -> None:
        """同步规则来源绑定并保留管理员显式授予或撤销。"""
        desired = set(refs)
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            require_live_agent(db, agent_id)
            for ref in desired:
                require_member(db, ref)
            members = read_instance_members(db, agent_id) or []
            changed = False
            for entry in members:
                axes = entry.setdefault("axes", {})
                if axes.get("grant_source") == "admin":
                    continue
                was = axes.get("bind") is True
                if was:
                    ref = bound_member_ref(entry)
                    keep = ref in desired
                else:
                    keep = False
                if was and not keep:
                    axes["bind"] = False
                    axes.pop("tools", None)
                    changed = True
            for ref in desired:
                entry = next((item for item in members if _same_member(item, ref)), None)
                if entry is None:
                    entry = self._new_entry(ref, src="template")
                    members.append(entry)
                    changed = True
                axes = entry.setdefault("axes", {})
                if axes.get("grant_source") == "admin":
                    continue
                if axes.get("bind") is not True:
                    axes["bind"] = True
                    axes.pop("tools", None)
                    changed = True
                if axes.get("visible") is not True:
                    axes["visible"] = True
                    changed = True
            if changed:
                write_instance_members(db, agent_id, members)

    def bind(self, agent_id: str, name: str, ref: ToolRef) -> BoundTool:
        """为一个已绑定工具成员配置模型可用的名字。"""
        with transaction(self._db):
            return self.bind_in_transaction(agent_id, name, ref)

    def _tool_from_entry(self, agent_id: str, entry: dict, alias: str, meta: dict) -> BoundTool:
        ref = bound_member_ref(entry)
        definition = self.catalog.tool_spec(ref)
        if definition is None:
            raise CoreError(
                "BOUND_MEMBER_MISSING",
                f"绑定的能力成员缺失：{member_label(entry)}（能力定义不存在）",
            )
        spec = ToolSpec(ref.member, definition.description, definition.parameters)
        return BoundTool(str(meta["id"]), alias, ref, spec)

    def bind_in_transaction(
        self,
        agent_id: str,
        name: str,
        ref: ToolRef,
        *,
        managed: bool = False,
        agent_default: bool = True,
    ) -> BoundTool:
        """在调用方事务中为绑定成员新增/复用别名，不写独立绑定表。"""
        db = self._db
        if not db.in_transaction:
            raise RuntimeError("工具绑定须在写事务内提交")
        identifier(name, "工具绑定名")
        if self.conversation_available(ref):
            raise CoreError("TOOL_UNAVAILABLE", "纯文本对话能力没有工具入口")
        component = self.component_tools.version(ref.package, ref.version)
        if self.skill_available(ref) or (
            component and component.definition and ref.member in component.definition.skills
        ):
            raise CoreError("TOOL_UNAVAILABLE", "Skill 没有工具入口")
        require_live_agent(db, agent_id)
        members = self._raw_members(agent_id)
        entries = [item for item in members if is_member_bound(item)]
        refs = self._tool_refs(entries)
        entry = next((item for item in entries if bound_member_ref(item) == ref), None)
        if entry is None:
            raise CoreError("ABILITY_DENIED", "Agent 尚未获授该能力成员")
        existing = [
            (item, alias, meta)
            for item in entries
            for alias, meta in effective_tools(agent_id, item, refs).items()
        ]
        for other, alias, meta in existing:
            if alias == name:
                bound = self._tool_from_entry(agent_id, other, alias, meta)
                if bound.ref != ref:
                    raise name_conflict(name, ref, bound.ref)
                if agent_default and not meta.get("default"):
                    tools = materialize_tools(agent_id, other, refs)
                    tools[alias]["default"] = True
                    write_instance_members(db, agent_id, members)
                return bound
        if managed and not self.managed_declarable(ref):
            raise CoreError("TOOL_UNAVAILABLE", "默认绑定需要受管工具声明")
        if (
            managed
            or self.managed_declarable(ref)
            or any(entry == ref or entry.member == name for entry in SYSTEM_ENTRIES)
        ):
            validate_alias(name, ref)
        tools = materialize_tools(agent_id, entry, refs)
        if agent_default:
            for alias in list(tools):
                if alias != name:
                    tools.pop(alias)
            for bound_entry in entries:
                if bound_entry is entry:
                    continue
                bound_tools = materialize_tools(agent_id, bound_entry, refs)
                for meta in bound_tools.values():
                    if meta.get("default") is True:
                        meta["default"] = False
        tools[name] = {"id": uuid4().hex, "default": agent_default}
        write_instance_members(db, agent_id, members)
        return self._tool_from_entry(agent_id, entry, name, tools[name])

    def instance_member_snapshot(self, agent_id: str) -> list[dict]:
        """读取该实例当前保存的完整成员池。"""
        require_agent(self._db, agent_id)
        return self._raw_members(agent_id)

    def replace_instance_members(
        self, agent_id: str, members: list[dict], bound_refs: Iterable[ToolRef]
    ) -> bool:
        """整体替换成员池及绑定状态；别名与工具只由该池派生。"""
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            require_live_agent(db, agent_id)
            for ref in bound_refs:
                require_member(db, ref)
            before = read_instance_members(db, agent_id) or []
            if before == members:
                return False
            write_instance_members(db, agent_id, members)
            return True

    def binding_snapshot(self, agent_id: str) -> dict:
        """读取 Agent 默认工具及用于批量更新的版本。"""
        return binding_snapshot(self.authorized_tools(agent_id, defaults_only=True))

    def replace_bindings(
        self, agent_id: str, expected_version: str, bindings: tuple[tuple[str, ToolRef], ...]
    ) -> tuple[dict, bool]:
        """按预期版本原子替换默认工具名，保留未变化的绑定标识。"""
        with transaction(self._db):
            require_live_agent(self._db, agent_id)
            current = self.authorized_tools(agent_id, defaults_only=True)
            before = binding_snapshot(current)
            if before["version"] != expected_version:
                raise CoreError("BINDING_VERSION_CONFLICT", "默认绑定已变更，请重新读取配置")
            desired = indexed_bindings(bindings, existing={tool.name: tool.ref for tool in current})
            unchanged = set()
            for tool in current:
                if desired.get(tool.name) == tool.ref:
                    unchanged.add(tool.name)
                else:
                    self.unbind(agent_id, tool.name)
            for name, ref in desired.items():
                if name not in unchanged:
                    self.bind_in_transaction(agent_id, name, ref, managed=True)
            after = self.binding_snapshot(agent_id)
            return after, after != before

    def unbind(self, agent_id: str, name: str) -> bool:
        """移除一个模型工具名；若别名已空则解除成员绑定。"""
        require_agent(self._db, agent_id)
        members = self._raw_members(agent_id)
        entries = [entry for entry in members if is_member_bound(entry)]
        refs = self._tool_refs(entries)
        target: tuple[dict, dict] | None = None
        for entry in entries:
            tools = effective_tools(agent_id, entry, refs)
            if name in tools:
                target = (entry, tools)
                break
        if target is None:
            return False
        entry, tools = target
        explicit = materialize_tools(agent_id, entry, refs)
        explicit.pop(name, None)
        if not explicit:
            entry["axes"].pop("tools", None)
            entry["axes"]["bind"] = False
        write_instance_members(self._db, agent_id, members)
        return True

    def authorized_tools(
        self, agent_id: str, *, defaults_only: bool = False, strict: bool = True
    ) -> tuple[BoundTool, ...]:
        """读取绑定成员当前有效的工具名与定义；缺实现时运行路径严格失败，管理视图可跳过。"""
        require_agent(self._db, agent_id)
        entries = self._bound_entries(agent_id)
        self._validate_bound_entries(entries)
        all_refs = self._tool_refs(entries)
        tools: list[BoundTool] = []
        for entry in entries:
            ref = bound_member_ref(entry)
            if ref not in all_refs:
                continue
            problem = self.member_problem(ref)
            if problem is not None and strict:
                raise CoreError(
                    "BOUND_MEMBER_MISSING",
                    f"绑定的能力成员缺失：{member_label(entry)}（{problem}）",
                )
            for alias, meta in effective_tools(agent_id, entry, all_refs).items():
                if defaults_only and meta.get("default") is not True:
                    continue
                tools.append(self._tool_from_entry(agent_id, entry, alias, meta))
        return tuple(sorted(tools, key=lambda item: item.name))

    def clear_default(self, agent_id: str, name: str, ref: ToolRef) -> bool:
        """撤销指定别名；别名全部移除时从成员池解除该成员绑定。"""
        if not self._db.in_transaction:
            raise RuntimeError("默认工具变更须在写事务内提交")
        members = self._raw_members(agent_id)
        entries = [entry for entry in members if is_member_bound(entry)]
        refs = self._tool_refs(entries)
        entry = next((item for item in entries if bound_member_ref(item) == ref), None)
        if entry is None:
            return False
        if name not in effective_tools(agent_id, entry, refs):
            return False
        return self.unbind(agent_id, name)

    def binding_current(self, agent_id: str, tool: BoundTool, *, managed: bool) -> bool:
        """核对冻结声明仍对应实例当前绑定与别名身份。"""
        try:
            require_agent(self._db, agent_id)
            entries = self._bound_entries(agent_id)
            self._validate_bound_entries(entries)
            refs = self._tool_refs(entries)
        except CoreError:
            return False
        if managed and not self.managed_declarable(tool.ref):
            return False
        if managed and is_system_binding(tool):
            return self.explain(agent_id, tool.ref).allowed
        for entry in entries:
            ref = bound_member_ref(entry)
            if ref != tool.ref:
                continue
            meta = effective_tools(agent_id, entry, refs).get(tool.name)
            return meta is not None and meta.get("id") == tool.binding_id
        return False

    def tools(self, run: AgentRun) -> tuple[BoundTool, ...]:
        """投影本次运行已绑定且宿主可执行的工具。"""
        require_run(self._db, run)
        return tuple(
            tool for tool in self.authorized_tools(run.agent_id) if self.executable(tool.ref)
        )

    async def execute(
        self,
        run: AgentRun,
        bound: BoundTool,
        arguments: dict[str, JsonValue],
        *,
        managed: bool = False,
        address: ManagedCallAddress | None = None,
        approval: ApprovedPlan | None = None,
        check_claim: Callable[[], object] | None = None,
        tool_call_id: str | None = None,
    ) -> ToolOutcome:
        """重新核定精确绑定与受管只读来源，再由宿主执行工具。"""

        def authorize() -> None:
            if check_claim is not None:
                check_claim()
            require_run(self._db, run)
            if not self.binding_current(run.agent_id, bound, managed=managed):
                raise CoreError("ABILITY_DENIED", "工具绑定已失效")

        if managed:
            return await self._execute_managed(
                run, bound.ref, arguments, address, approval, authorize, tool_call_id
            )
        authorize()
        return await self._invoke(run, bound.ref, arguments)

    async def execute_on_demand(
        self,
        run: AgentRun,
        ref: ToolRef,
        arguments: dict[str, JsonValue],
        *,
        address: ManagedCallAddress,
        approval: ApprovedPlan | None,
        authorize_call: Callable[[], None],
        tool_call_id: str | None = None,
    ) -> ToolOutcome:
        """用原调用地址执行已固定的精确成员，发出效果前复核授权。"""

        def authorize() -> None:
            authorize_call()
            require_run(self._db, run)
            if not generic_target(ref) or not self.explain(run.agent_id, ref).allowed:
                raise CoreError("ABILITY_DENIED", "按需调用目标未获授权")

        return await self._execute_managed(
            run, ref, arguments, address, approval, authorize, tool_call_id
        )

    async def _execute_managed(
        self,
        run: AgentRun,
        ref: ToolRef,
        arguments: dict[str, JsonValue],
        address: ManagedCallAddress | None,
        approval: ApprovedPlan | None,
        authorize: Callable[[], None],
        tool_call_id: str | None,
    ) -> ToolOutcome:
        authorize()
        if not self.managed_declarable(ref) or not self.trusted_managed(ref):
            raise CoreError("TOOL_UNAVAILABLE", "受管工具的执行入口不可用")
        if ref in self._actions:
            raise CoreError("ABILITY_DENIED", "该动作须通过轮次的专用结算入口")
        if self.component_tools.declares(ref):
            if address is None:
                raise CoreError("ABILITY_DENIED", "组件工具执行缺少受管调用地址")
            return await self.component_tools.execute(
                ref, address, arguments, approval=approval, authorize=authorize
            )
        if handler := self._hosted.get(ref):
            if address is None or tool_call_id is None:
                raise CoreError("ABILITY_DENIED", "执行端口缺少原领取或调用编号")

            def authorize_host() -> None:
                authorize()
                if self._hosted.get(ref) is not handler:
                    raise CoreError("TOOL_UNAVAILABLE", "受管来源已重新装配")

            invocation = HostInvocation(tool_call_id, address, authorize_host)
            payload = json.loads(encode_tool_json(arguments))
            try:
                result = await handler(run, payload, invocation)
            except CoreError:
                raise
            except Exception:
                raise CoreError("TOOL_FAILED", "受管来源执行失败") from None
            return json.loads(encode_tool_json(result))
        return await self._invoke(run, ref, arguments)

    async def execute_granted(
        self, run: AgentRun, ref: ToolRef, arguments: dict[str, JsonValue]
    ) -> ToolOutcome:
        """直接调用当前绑定的精确成员，适用于模型发现后的一次性调用。"""
        require_run(self._db, run)
        if not self.explain(run.agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "能力成员授权已失效")
        for entry in self._bound_entries(run.agent_id):
            if bound_member_ref(entry) == ref:
                problem = self.member_problem(ref)
                if problem is not None:
                    raise CoreError(
                        "BOUND_MEMBER_MISSING",
                        f"绑定的能力成员缺失：{member_label(entry)}（{problem}）",
                    )
        return await self._invoke(run, ref, arguments)

    async def _invoke(
        self, run: AgentRun, ref: ToolRef, arguments: dict[str, JsonValue]
    ) -> ToolOutcome:
        handler = self._handler(ref)
        if handler is None:
            raise CoreError("TOOL_UNAVAILABLE", "当前宿主没有该工具的执行入口")
        if not isinstance(arguments, dict):
            raise CoreError("INVALID_TOOL_JSON", "工具调用参数必须是 JSON 对象")
        payload = json.loads(encode_tool_json(arguments))
        try:
            result = await handler(run, payload)
        except CoreError:
            raise
        except Exception as exc:
            raise CoreError("TOOL_FAILED", "工具执行失败") from exc
        if isinstance(result, TurnCompletion):
            return result
        return json.loads(encode_tool_json(result))
