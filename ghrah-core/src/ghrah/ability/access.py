"""按 Agent 核定授权、绑定工具并在执行前重新检查。"""

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from uuid import uuid4

from ghrah.ability.assembly_access import assembled_tools, assembly_refs, is_assembly_agent
from ghrah.ability.binding_policy import (
    binding_snapshot,
    indexed_bindings,
    name_conflict,
    validate_alias,
)
from ghrah.ability.catalog import AbilityCatalog, require_member
from ghrah.ability.component_tools import ComponentTools
from ghrah.ability.execution.invocation import HostedTool, HostInvocation
from ghrah.ability.records import (
    BoundTool,
    GrantDecision,
    JsonValue,
    ToolHandler,
    ToolOutcome,
    ToolRef,
    ToolSpec,
    encode_tool_json,
)
from ghrah.ability.system_entries import SYSTEM_ENTRIES, generic_target, is_system_binding
from ghrah.agents.directory import AgentRun, require_agent, require_run
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.retirement import require_live_agent
from ghrah.agents.termination import TurnCompletion
from ghrah.agents.tool_approval import ApprovedPlan
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from ghrah.validation import identifier

VISIBLE_TOOLS = """
SELECT b.binding_id, b.name, b.package, b.version, b.member, m.description, m.parameters
FROM tool_bindings b JOIN allowed_tool_grants g USING (agent_id, package, version, member)
JOIN ability_members m USING (package, version, member)
WHERE b.agent_id = ?
"""


def _bound_tool(row: sqlite3.Row) -> BoundTool:
    ref = ToolRef(row["package"], row["version"], row["member"])
    return BoundTool(
        row["binding_id"],
        row["name"],
        ref,
        ToolSpec(ref.member, row["description"], json.loads(row["parameters"])),
    )


def _remove_denied_bindings(db: sqlite3.Connection, agent_id: str) -> None:
    db.execute(
        """
        DELETE FROM tool_bindings AS b WHERE b.agent_id = ? AND NOT EXISTS (
            SELECT 1 FROM allowed_tool_grants g WHERE (g.agent_id, g.package, g.version, g.member)
                = (b.agent_id, b.package, b.version, b.member)
        )
    """,
        (agent_id,),
    )


class AbilityAccess:
    """宿主写入授权，Agent 实例只能调用当下仍有效的绑定。"""

    def __init__(self, db: sqlite3.Connection, handlers: Mapping[ToolRef, ToolHandler]) -> None:
        self._db = db
        self._handlers = dict(handlers)
        self._package_handlers: dict[ToolRef, ToolHandler] = {}
        self._hosted: dict[ToolRef, HostedTool] = {}
        self._skills: set[ToolRef] = set()
        self._skill_contents: dict[ToolRef, str] = {}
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
        skill_contents: Mapping[ToolRef, str] | None = None,
        conversations: Iterable[ToolRef] = (),
        readonly: Iterable[ToolRef] = (),
        managed_effects: Iterable[ToolRef] = (),
        managed_declarations: Iterable[ToolRef] = (),
        hosted: Mapping[ToolRef, HostedTool] | None = None,
        skill_scripts: Mapping[ToolRef, tuple[str, ...]] | None = None,
        transactional_actions: Iterable[ToolRef] = (),
    ) -> None:
        """替换能力声明、执行器及已捕获技能。"""
        self._package_handlers = dict(handlers)
        self._hosted = dict(hosted or {})
        self._skills = set(skills)
        self._skill_contents = dict(skill_contents or {})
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
        """核对 Core 是否认可该版本的受管工具声明。"""
        return ref in self._managed_declarations or self.component_tools.declares(ref)

    def trusted_managed(self, ref: ToolRef) -> bool:
        """检查当前是否装配经验证的受管入口。"""
        return (
            ref in self._readonly
            or ref in self._effects
            or ref in self._hosted
            or ref in self._actions
            or self.component_tools.online(ref)
        )

    def trusted_managed_effect(self, ref: ToolRef) -> bool:
        """检查当前是否装配有独立提交边界的受管效果入口。"""
        return ref in self._effects or ref in self._actions

    def _handler(self, ref: ToolRef) -> ToolHandler | None:
        if self.conversation_available(ref) or self.component_tools.declares(ref):
            return None
        return self._package_handlers.get(ref) or self._handlers.get(ref)

    def explain(self, agent_id: str, ref: ToolRef) -> GrantDecision:
        """说明一个工具成员对该 Agent 的有效权限及来源。"""
        require_agent(self._db, agent_id)
        require_member(self._db, ref)
        assembled = assembly_refs(self._db, agent_id)
        if assembled is not None:
            return GrantDecision(ref in assembled, "template" if ref in assembled else None)
        row = self._db.execute(
            """
            SELECT source, allowed FROM ability_grants
            WHERE (agent_id, package, version, member) = (?, ?, ?, ?)
            ORDER BY source = 'admin' DESC LIMIT 1
        """,
            (agent_id, ref.package, ref.version, ref.member),
        ).fetchone()
        if row is None:
            return GrantDecision(False, None)
        return GrantDecision(bool(row["allowed"]), row["source"])

    def grant(self, agent_id: str, ref: ToolRef) -> bool:
        """为该 Agent 持久化管理员授权。"""
        return self._admin_decision(agent_id, ref, True)

    def revoke(self, agent_id: str, ref: ToolRef) -> bool:
        """记录管理员撤销，并移除对此成员不再有效的绑定。"""
        return self._admin_decision(agent_id, ref, False)

    def _admin_decision(self, agent_id: str, ref: ToolRef, allowed: bool) -> bool:
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            require_live_agent(db, agent_id)
            require_member(db, ref)
            if is_assembly_agent(db, agent_id):
                raise CoreError("INVALID_ARGUMENT", "装配实例的成员仅由快照决定")
            changed = (
                db.execute(
                    """
                INSERT INTO ability_grants (agent_id, package, version, member, source, allowed)
                VALUES (?, ?, ?, ?, 'admin', ?)
                ON CONFLICT(agent_id, package, version, member, source)
                DO UPDATE SET allowed = excluded.allowed WHERE allowed <> excluded.allowed
            """,
                    (agent_id, ref.package, ref.version, ref.member, allowed),
                ).rowcount
                == 1
            )
            if not allowed:
                _remove_denied_bindings(db, agent_id)
            return changed

    def bindings(self, agent_id: str, ref: ToolRef) -> tuple[str, ...]:
        """列出该 Agent 为能力成员持久绑定的工具名。"""
        require_agent(self._db, agent_id)
        require_member(self._db, ref)
        if is_assembly_agent(self._db, agent_id):
            return tuple(t.name for t in assembled_tools(self._db, agent_id) if t.ref == ref)
        rows = self._db.execute(
            """
            SELECT name FROM tool_bindings
            WHERE (agent_id, package, version, member) = (?, ?, ?, ?) ORDER BY name
            """,
            (agent_id, ref.package, ref.version, ref.member),
        )
        return tuple(row["name"] for row in rows)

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

    def is_assembly(self, agent_id: str) -> bool:
        """判断该 Agent 是否使用完整快照装配。"""
        return is_assembly_agent(self._db, agent_id)

    def assembly_skill_context(self, agent_id: str) -> str:
        """按快照顺序返回已授权且已捕获正文的技能段，供初始系统上下文使用。"""
        refs = assembly_refs(self._db, agent_id)
        if refs is None:
            return ""
        sections = []
        for ref in refs:
            content = self._skill_contents.get(ref) if ref in self._skills else None
            if content is None:
                continue
            sections.append(
                f'<skill name="{ref.member}" package="{ref.package}" version="{ref.version}">\n'
                f"{content.rstrip()}\n</skill>"
            )
        return "\n\n".join(sections)

    def skill_scripts(self, ref: ToolRef) -> tuple[str, ...]:
        """读取部署已接纳的脚本键，脚本范围在轮次领取时固定。"""
        return self._skill_scripts.get(ref, ())

    def conversation_available(self, ref: ToolRef) -> bool:
        """报告宿主是否提供此纯文本回复能力。"""
        return ref in self._conversations

    def allows_conversation(self, run: AgentRun) -> bool:
        """核对本次运行是否获授纯文本回复能力。"""
        require_run(self._db, run)
        return any(self.explain(run.agent_id, ref).allowed for ref in self._conversations)

    def granted_members(self, agent_id: str) -> tuple[ToolRef, ...]:
        """列出 Agent 当前获授的精确成员引用。"""
        require_agent(self._db, agent_id)
        assembled = assembly_refs(self._db, agent_id)
        if assembled is not None:
            return tuple(
                sorted(set(assembled), key=lambda ref: (ref.package, ref.version, ref.member))
            )
        rows = self._db.execute(
            "SELECT package, version, member FROM allowed_tool_grants WHERE agent_id = ? "
            "ORDER BY package, version, member",
            (agent_id,),
        )
        return tuple(ToolRef(*row) for row in rows)

    def apply_template_grants(self, agent_id: str, refs: Iterable[ToolRef]) -> None:
        """替换宿主核定的模板授予集合，保留管理员的显式决策。"""
        desired = set(refs)
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            require_live_agent(db, agent_id)
            for ref in desired:
                require_member(db, ref)
            db.execute(
                "DELETE FROM ability_grants WHERE agent_id = ? AND source = 'template'",
                (agent_id,),
            )
            db.executemany(
                """
                INSERT INTO ability_grants (agent_id, package, version, member, source, allowed)
                VALUES (?, ?, ?, ?, 'template', 1)
            """,
                ((agent_id, ref.package, ref.version, ref.member) for ref in desired),
            )
            _remove_denied_bindings(db, agent_id)

    def bind(self, agent_id: str, name: str, ref: ToolRef) -> BoundTool:
        """为一个已获授权的工具成员配置模型可用的名字。"""
        with transaction(self._db):
            return self.bind_in_transaction(agent_id, name, ref)

    def bind_in_transaction(
        self,
        agent_id: str,
        name: str,
        ref: ToolRef,
        *,
        managed: bool = False,
        agent_default: bool = True,
    ) -> BoundTool:
        """在调用方事务中创建或复用同一成员的持久名字。"""
        db = self._db
        if not db.in_transaction:
            raise RuntimeError("工具绑定须在写事务内提交")
        identifier(name, "工具绑定名")
        if is_assembly_agent(db, agent_id):
            raise CoreError("INVALID_ARGUMENT", "装配实例的工具名由快照派生，不能单独绑定")
        if self.conversation_available(ref):
            raise CoreError("TOOL_UNAVAILABLE", "纯文本对话能力没有工具入口")
        require_live_agent(db, agent_id)
        if not self.explain(agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "Agent 尚未获授该能力成员")
        component = self.component_tools.version(ref.package, ref.version)
        if self.skill_available(ref) or (
            component and component.definition and ref.member in component.definition.skills
        ):
            raise CoreError("TOOL_UNAVAILABLE", "Skill 没有工具入口")
        existing = db.execute(VISIBLE_TOOLS + " AND b.name = ?", (agent_id, name)).fetchone()
        if existing is not None:
            bound = _bound_tool(existing)
            if bound.ref != ref:
                raise name_conflict(name, ref, bound.ref)
            if agent_default:
                db.execute(
                    "UPDATE tool_bindings SET agent_default = 1 "
                    "WHERE binding_id = ? AND agent_default = 0",
                    (bound.binding_id,),
                )
            return bound
        if managed and not self.managed_declarable(ref):
            raise CoreError("TOOL_UNAVAILABLE", "默认绑定需要受管工具声明")
        if (
            managed
            or self.managed_declarable(ref)
            or any(entry == ref or entry.member == name for entry in SYSTEM_ENTRIES)
        ):
            validate_alias(name, ref)
        db.execute(
            """
            INSERT INTO tool_bindings
                (binding_id, agent_id, name, package, version, member, agent_default)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (uuid4().hex, agent_id, name, ref.package, ref.version, ref.member, agent_default),
        )
        return _bound_tool(
            db.execute(VISIBLE_TOOLS + " AND b.name = ?", (agent_id, name)).fetchone()
        )

    def binding_snapshot(self, agent_id: str) -> dict:
        """读取 Agent 默认工具及用于批量更新的版本。"""
        return binding_snapshot(self.authorized_tools(agent_id, defaults_only=True))

    def replace_bindings(
        self, agent_id: str, expected_version: str, bindings: tuple[tuple[str, ToolRef], ...]
    ) -> tuple[dict, bool]:
        """按预期版本原子替换默认工具，保留未改变的绑定标识。"""
        with transaction(self._db):
            require_live_agent(self._db, agent_id)
            if is_assembly_agent(self._db, agent_id):
                raise CoreError("INVALID_ARGUMENT", "装配实例的默认工具由快照派生，不能替换绑定")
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
        """移除一个模型工具名，保留底层授权。"""
        require_agent(self._db, agent_id)
        return (
            self._db.execute(
                "DELETE FROM tool_bindings WHERE agent_id = ? AND name = ?", (agent_id, name)
            ).rowcount
            == 1
        )

    def authorized_tools(
        self, agent_id: str, *, defaults_only: bool = False
    ) -> tuple[BoundTool, ...]:
        """读取 Agent 当前获授的持久工具绑定及定义。"""
        require_agent(self._db, agent_id)
        if is_assembly_agent(self._db, agent_id):
            return assembled_tools(self._db, agent_id)
        query = VISIBLE_TOOLS + (" AND b.agent_default = 1" if defaults_only else "")
        return tuple(map(_bound_tool, self._db.execute(query + " ORDER BY b.name", (agent_id,))))

    def clear_default(self, agent_id: str, name: str, ref: ToolRef) -> bool:
        """移除继承用的默认选择，保留显式分支持有的绑定身份。"""
        if not self._db.in_transaction:
            raise RuntimeError("默认工具变更须在写事务内提交")
        return (
            self._db.execute(
                """UPDATE tool_bindings SET agent_default = 0
                   WHERE (agent_id, name, package, version, member) = (?, ?, ?, ?, ?)
                     AND agent_default = 1""",
                (agent_id, name, ref.package, ref.version, ref.member),
            ).rowcount
            == 1
        )

    def binding_current(self, agent_id: str, tool: BoundTool, *, managed: bool) -> bool:
        """核对冻结声明仍对应当前授权及原绑定身份。"""
        if is_assembly_agent(self._db, agent_id):
            return any(
                current.binding_id == tool.binding_id
                and current.name == tool.name
                and current.ref == tool.ref
                for current in assembled_tools(self._db, agent_id)
            )
        if managed and not self.managed_declarable(tool.ref):
            return False
        if managed and is_system_binding(tool):
            return self.explain(agent_id, tool.ref).allowed
        row = self._db.execute(
            VISIBLE_TOOLS + " AND b.binding_id = ?", (agent_id, tool.binding_id)
        ).fetchone()
        return row is not None and (row["name"], row["package"], row["version"], row["member"]) == (
            tool.name,
            tool.ref.package,
            tool.ref.version,
            tool.ref.member,
        )

    def tools(self, run: AgentRun) -> tuple[BoundTool, ...]:
        """投影本次运行已获授权且宿主可以执行的工具。"""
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
        assembled = self.is_assembly(run.agent_id) and self.explain(run.agent_id, ref).allowed
        if not assembled and (not self.managed_declarable(ref) or not self.trusted_managed(ref)):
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
        """直接调用已获授成员，适用于模型发现后的一次性调用。"""
        require_run(self._db, run)
        if not self.explain(run.agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "能力成员授权已失效")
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
