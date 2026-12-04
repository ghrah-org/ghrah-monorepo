# SPDX-License-Identifier: Apache-2.0
"""单个受信 Agent/run 的工具面：定义装配、按需加载和执行路由。"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Collection
from dataclasses import asdict, replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghrah.ability.access.errors import AccessError
from ghrah.ability.access.startup import (
    ONLINE_QUERY_INSTANCE,
    ONLINE_QUERY_PACKAGE,
    ONLINE_QUERY_TOOL,
)
from ghrah.ability.access.store import AccessIdentity, MemberFence
from ghrah.ability.execution.base import Ability
from ghrah.ability.execution.directory import WorkingDirectory
from ghrah.ability.execution.invocation import OperationCall
from ghrah.ability.scripts.runner import execute_run_script
from ghrah.ability.surface.assembly import SurfaceAssemblyError, SurfaceThresholds, assemble_surface
from ghrah.ability.surface.catalog import SurfaceCatalog, SurfaceTool, read_agent_catalog
from ghrah.ability.surface.config import (
    DEFAULT_LOADED_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    STATIC_ABS_LIMIT,
    SurfaceConfig,
)
from ghrah.ability.surface.naming import META_TOOL_NAMES, RESERVED_TOOL_NAMES
from ghrah.context.token_estimator import effective_length
from ghrah.core.ability_protocol import AbilityProtocol
from ghrah.types.results import ActionOutcome, ActionResult

logger = logging.getLogger(__name__)
DISCLOSURE_GUIDANCE = (
    "When the visible tools are insufficient, use search_tools to discover granted tools, "
    "then describe_tool to inspect their schemas. Described tools may be called directly on "
    "the next turn; execute_tool is also available. Discovery never grants new permissions."
)

_UNBOUND_SKILLS_TEMPLATE = (
    "<system-reminder>\n"
    "These skills are available but not bound to this session: {names}. "
    "Call bind_member with a catalog name (for example `{example}`) to bind one; "
    "unbound skills are not part of the catalog above.\n"
    "</system-reminder>"
)


def _member_forms(name: str) -> set[str]:
    """成员全名的等价形态。

    能力定义侧对单层身份包输出两段名（``research.research``），模板/快照用三段
    规范名（``research.research.research``）；绑定集合的比较必须两种都认。
    """
    parts = name.split(".")
    if len(parts) == 3 and parts[0] == parts[1]:
        return {name, f"{parts[0]}.{parts[2]}"}
    if len(parts) == 2 and parts[0] == parts[1]:
        return {name, f"{parts[0]}.{parts[1]}.{parts[1]}"}
    return {name}


def _unbound_skills_note(names: list[str]) -> str:
    """可见但未绑定技能的提示：只给名字和绑定入口，不展开摘要。"""
    return _UNBOUND_SKILLS_TEMPLATE.format(
        names=", ".join(f"`{name}`" for name in names), example=names[0]
    )


def _failure(message: str) -> ActionResult:
    return ActionResult(ActionOutcome.FAILURE, {"error": message})


def _cost(definitions: list[dict[str, Any]]) -> int:
    return sum(
        max(1, effective_length(json.dumps(item, ensure_ascii=False, sort_keys=True)))
        for item in definitions
    )


class ToolSurfaceRuntime:
    """从关系库单向重建可见面；加载状态仅在本次运行有效。"""

    def __init__(
        self,
        *,
        store: Any,
        source: Any,
        agent: str,
        table: Any,
        config: SurfaceConfig | None = None,
        thresholds: SurfaceThresholds | None = None,
        search_limit: int = DEFAULT_SEARCH_LIMIT,
        loaded_limit: int = DEFAULT_LOADED_LIMIT,
        bound: Collection[str] | None = None,
        on_bound_change: Callable[[frozenset[str]], Awaitable[None]] | None = None,
        member_snapshot: Callable[[], Awaitable[list[Any] | None]] | None = None,
        scripts_enabled: bool = True,
        directory: WorkingDirectory | None = None,
        ceiling: tuple[str, ...] = (),
        build_online_query: Callable[[MemberFence], Awaitable[AbilityProtocol]] | None = None,
    ) -> None:
        if type(loaded_limit) is not int or loaded_limit < 0:
            raise ValueError("loaded_limit 必须是非负整数")
        self.store, self.source, self.agent, self.table = store, source, agent, table
        self.config = config.model_copy(deep=True) if config is not None else SurfaceConfig()
        self.thresholds = thresholds or SurfaceThresholds()
        self.loaded_limit, self.search_limit = loaded_limit, search_limit
        self.run = ""
        self.closed = False
        self.progressive = False
        self.executor: Any = None
        self._loaded: dict[str, tuple] = {}
        self._static_names: set[str] = set()
        self._lru: OrderedDict[str, None] = OrderedDict()
        self._audit: list[dict[str, Any]] = []
        self._skill_digest: str | None = None
        # 绑定集合（成员全名）：权威在实例快照，这里只做镜像；None 表示调用方
        # 没有提供成员轴（旧路径），按"全部可见成员都常驻"处理。
        self._bound: set[str] | None = set(bound) if bound is not None else None
        self._on_bound_change = on_bound_change
        # 实例快照成员的只读回调（`search_tools` 读 axes）；None = 未接线实例库。
        self._member_snapshot = member_snapshot
        self.scripts_enabled = scripts_enabled
        self._directory = directory
        self._ceiling = ceiling
        self._build_online_query = build_online_query
        self._online_query: tuple[MemberFence, AbilityProtocol] | None = None
        self.online_query_failure: tuple[str, int, int, str] | None = None

    def bind_run(self, run: str) -> None:
        """由生命周期边界固定 run，不允许旧对象绑定新代次。"""
        if not run or self.closed or (self.run and self.run != run):
            raise ValueError("工具面不能绑定另一运行代次")
        self.run = run

    def validate_call(self, call: OperationCall) -> None:
        """调用身份只能来自同一受信装配，不从参数或消息中取身份。"""
        identity = call.identity
        if (
            self.closed
            or not self.run
            or (identity.project_id, identity.agent, identity.run)
            != (self.store.scope_id, self.agent, self.run)
            or self.store.current_run(self.agent) != self.run
        ):
            raise AccessError("access_denied")

    def _ability(self, tool: SurfaceTool) -> Any:
        """只匹配本次物化的同一工具、实例、别名、成员与版本。"""
        for ability in self.table:
            reference = getattr(ability, "member_reference", None)
            if (
                reference is not None
                and ability.name == tool.entry.tool_name
                and (
                    reference.instance_id,
                    reference.alias,
                    reference.member,
                    reference.version_digest,
                )
                == (
                    tool.entry.member.instance_id,
                    tool.entry.package,
                    tool.entry.member.member,
                    tool.version_digest,
                )
            ):
                return ability
        return None

    async def sync_online_query(
        self,
        register: Callable[[AbilityProtocol], str],
        unregister: Callable[[str], None],
    ) -> None:
        """在 Actor 的迭代边界应用已授予且显式绑定的内置只读查询。"""
        build = self._build_online_query
        if build is None or self.closed or not self.run:
            return
        previous = self._online_query
        if previous is None and any(ability.name == ONLINE_QUERY_TOOL for ability in self.table):
            return
        actor = AccessIdentity(self.store.scope_id, self.agent, self.run)
        try:
            fence = await self.store.resolve_bound_tool(actor, ONLINE_QUERY_TOOL)
        except AccessError:
            fence = None
        if previous is not None:
            old_fence, old_ability = previous
            if old_fence == fence:
                return
            unregister(old_ability.name)
            self.table.remove(old_ability)
            self._online_query = None
        if (
            fence is None
            or fence.instance_id != ONLINE_QUERY_INSTANCE
            or fence.member != ONLINE_QUERY_TOOL
        ):
            self.online_query_failure = None
            return
        try:
            catalog = await read_agent_catalog(self.agent, self.run, store=self.store)
            self._check_online_query_capacity(catalog)
            ability = await build(fence)
        except Exception as error:  # noqa: BLE001 — 单个工具装配失败不应阻断 Agent
            reason = str(error) if isinstance(error, SurfaceAssemblyError) else "执行器暂不可用"
            self.online_query_failure = (
                fence.run_id,
                fence.grant_revision,
                fence.tool_revision,
                reason,
            )
            logger.warning("Unable to build online agent query tool", exc_info=True)
            return
        try:
            await self.store.authorize(actor, fence)
        except AccessError:
            return
        if self.closed or self.run != self.store.current_run(self.agent):
            return
        register(ability)
        self.table.append(ability)
        self._online_query = (fence, ability)
        self.online_query_failure = None

    def _check_online_query_capacity(self, catalog: SurfaceCatalog) -> None:
        """给新查询保留常驻工具位，满载时保留当前工具面。"""
        ready = {
            tool.entry.tool_name: tool
            for tool in catalog.tools
            if tool.entry.available and self._ability(tool) is not None
        }
        regular = [
            tool.full_name for name, tool in ready.items() if name not in RESERVED_TOOL_NAMES
        ]
        if f"{ONLINE_QUERY_PACKAGE}.{ONLINE_QUERY_TOOL}" in regular:
            raise SurfaceAssemblyError("查询成员已通过其他工具名装配")
        if META_TOOL_NAMES - ready.keys() or (self._bound is None and self.config.mode == "static"):
            occupied = len(regular)
        else:
            configured = self.config.static if self._bound is None else self._bound
            occupied = len(set(regular).intersection(configured))
        if occupied >= STATIC_ABS_LIMIT:
            raise SurfaceAssemblyError("当前工具面已达到常驻工具上限")

    @staticmethod
    def _generation(tool: SurfaceTool) -> tuple:
        return (
            tool.entry.member.instance_id,
            tool.entry.package,
            tool.entry.member.member,
            tool.version_digest,
        )

    async def _catalog(self) -> Any:
        if self.closed:
            raise AccessError("access_denied")
        if self.table.ability_content is not None:
            await self.table.ability_content.view()  # 先更新受信 MCP 后端可用性。
        return await read_agent_catalog(self.agent, self.run, store=self.store)

    async def skill_reminder(self) -> str | None:
        """技能成员的注入文本：目录**每轮注入**，变化时改用"完整替换"口径。

        成员来自同一次关系快照（授权表）→ 统一成员记录 → 技能摘要。按绑定轴
        分流：绑定的技能进正式目录；可见但未绑定的技能只在一行提示里列出，
        告诉模型可以用 ``bind_member`` 按目录名绑定。目录为空且从未注入过、
        也没有可见技能时不占上下文。
        """
        from ghrah.ability.loading.skill_context import next_skill_reminder

        catalog = await self._catalog()
        skills = list(catalog.skills)
        bound_set = getattr(self, "_bound", None)
        if bound_set is None:
            bound, unbound = skills, []
        else:
            forms = {form for name in bound_set for form in _member_forms(name)}
            bound = [item for item in skills if item.member.member in forms]
            unbound = [item for item in skills if item.member.member not in forms]
        text, digest = next_skill_reminder(bound, self._skill_digest)
        self._skill_digest = digest
        if not bound and unbound:
            # 有技能但不绑定：不发"没有技能"的空目录文案，只给可发现提示。
            text = None
        if not unbound:
            return text
        note = _unbound_skills_note([item.catalog_name for item in unbound])
        return f"{text}\n\n{note}" if text else note

    async def refresh(self, max_context_length: int | None = None) -> list[dict[str, Any]]:
        """每轮从当前授权与执行对象装配；撤销、版本改变和停止会清理加载集。"""
        catalog = await self._catalog()
        ready = {
            tool.entry.tool_name: tool
            for tool in catalog.tools
            if tool.entry.available and self._ability(tool) is not None
        }
        for name in list(self._loaded):
            if name not in ready or self._loaded[name] != self._generation(ready[name]):
                self._loaded.pop(name)
                self._lru.pop(name, None)
        meta = [ready[name] for name in sorted(META_TOOL_NAMES) if name in ready]
        regular = [tool for name, tool in ready.items() if name not in RESERVED_TOOL_NAMES]
        controls = [
            ability.bind_tool()
            for ability in self.table
            if getattr(ability, "member_reference", None) is None
            and ability.name != "run_script"
            and ability.bind_tool() is not None
        ]
        view = await self.store.view(
            AccessIdentity(self.store.scope_id, self.agent, self.run), self.agent
        )
        scripts = any(
            script.available
            for node in view.abilities
            for skill in node.skills
            for script in skill.scripts
        )
        extras = controls + (
            [RunScriptTool(self).bind_tool()] if self.scripts_enabled and scripts else []
        )
        config = self.config
        online_query = ready.get(ONLINE_QUERY_TOOL) if self._online_query is not None else None
        online_static = {online_query.full_name} if online_query is not None else set()
        if self._bound is not None:
            # 绑定集合决定常驻集：bound 的成员进静态装配，其余可见成员留给
            # reset 发现（progressive）。成员消失（撤销/卸载）时自然掉出；
            # 技能成员没有工具形态，单独保留在集合里（由 skill_reminder 消费）。
            # 保留的元工具永远走 extras 通道，不能出现在 static 里（装配会拒绝）。
            bound_full = {
                tool.full_name
                for name, tool in ready.items()
                if name not in RESERVED_TOOL_NAMES
                and (self._bound is None or tool.full_name in self._bound)
            }
            skill_full = {
                form for item in catalog.skills for form in _member_forms(item.member.member)
            }
            keep = bound_full | skill_full
            # 快照里的成员名可能是三段规范名，而定义侧给出两段退化名；按等价
            # 形态判断保留，避免纯技能包的绑定被修剪掉。
            self._bound = {
                name for name in self._bound if name in keep or _member_forms(name) & keep
            }
            discoverable = [
                name
                for name, tool in ready.items()
                if tool.full_name not in self._bound | online_static
                and name not in RESERVED_TOOL_NAMES
            ]
            mode = "progressive" if discoverable else "static"
            config = config.model_copy(
                update={"mode": mode, "static": sorted(bound_full | online_static)}
            )
        elif online_static:
            config = config.model_copy(
                update={"static": sorted(set(config.static) | online_static)}
            )
        if len(meta) != len(META_TOOL_NAMES):
            # 显式撤销元工具后退回全量静态；仍受固定 64 项上限约束。
            config = config.model_copy(update={"mode": "static", "static": []})
        assembly = assemble_surface(
            regular,
            config=config,
            thresholds=self.thresholds,
            max_context_length=max_context_length,
            reserved_definition_tokens=_cost(extras),
        )
        self.progressive = assembly.mode == "progressive"
        if self.progressive:
            extras += [tool.definition() for tool in meta]
            assembly = assemble_surface(
                regular,
                config=config,
                thresholds=self.thresholds,
                max_context_length=max_context_length,
                reserved_definition_tokens=_cost(extras),
            )
        static_names = {entry.tool_name for entry in assembly.static}
        self._static_names = static_names
        for name in static_names & self._loaded.keys():
            self._loaded.pop(name)
            self._lru.pop(name, None)
        static = [ready[entry.tool_name].definition() for entry in assembly.static]
        loaded = []
        remaining = max(0, assembly.token_budget - _cost(static))
        for name in self._loaded:
            if name in static_names or not self.progressive:
                continue
            definition = ready[name].definition()
            cost = _cost([definition])
            if cost <= remaining:
                loaded.append(definition)
                remaining -= cost
        return static + loaded + extras

    async def bound_members(self) -> list[str]:
        """当前绑定成员的**全名**列表（空表示调用方没有提供成员轴）。"""
        return sorted(self._bound or ())

    async def set_member_bound(self, member_name: str, *, bind: bool) -> tuple[bool, str]:
        """把某个已获授成员绑定进/移出模型上下文，并立即持久化。

        操作成员按工具名（``search_tools`` 返回的名字）绑定；技能成员按目录名
        （``<alias>/<key>``，即技能目录里显示的名字）绑定。控制成员不允许变更。

        Args:
            member_name: 目标工具名或技能目录名。
            bind: True 绑定、False 解绑。

        Returns:
            ``(成功, 错误文案)``；控制成员与不可用成员拒绝变更。
        """
        catalog = await self._catalog()
        tool = next(
            (
                item
                for item in catalog.tools
                if item.entry.tool_name == member_name and member_name not in RESERVED_TOOL_NAMES
            ),
            None,
        )
        if tool is None:
            skill = next(
                (
                    item
                    for item in catalog.skills
                    if member_name in {item.catalog_name, item.member.member, item.member.key}
                ),
                None,
            )
            if skill is None:
                return (
                    False,
                    "Member not found in the current grant and selection; "
                    "use search_tools or the skill catalog",
                )
            if self._bound is None:
                self._bound = self._baseline_bindings(catalog)
            if bind:
                self._bound |= _member_forms(skill.member.member)
            else:
                self._bound -= _member_forms(skill.member.member)
            await self._persist_bound()
            return True, ""

        ability = self._ability(tool)
        if ability is None or getattr(ability, "member_reference", None) is None:
            return False, "Loop-control members cannot be bound or unbound"
        if bind and not tool.entry.available:
            return False, "Tool is unavailable; restore its backend first"
        if self._bound is None:
            self._bound = self._baseline_bindings(catalog)
        if bind:
            self._bound.add(tool.full_name)
        else:
            self._bound.discard(tool.full_name)
        await self._persist_bound()
        return True, ""

    @staticmethod
    def _baseline_bindings(catalog: Any) -> set[str]:
        """旧路径（无成员轴）首次变更时的基线：当前全部可见成员。"""
        return {
            item.full_name
            for item in catalog.tools
            if item.entry.available and item.entry.tool_name not in RESERVED_TOOL_NAMES
        } | {item.member.member for item in catalog.skills}

    async def _persist_bound(self) -> None:
        """把绑定集合写回实例快照；失败只告警，不回滚内存视图。"""
        if self._on_bound_change is None or self._bound is None:
            return
        try:
            await self._on_bound_change(frozenset(self._bound))
        except Exception:  # noqa: BLE001 — 持久化失败不该打断本轮工具面
            logger.warning(
                "Member binding persistence failed; keeping in-memory view", exc_info=True
            )

    def _touch(self, tool: SurfaceTool, *, load: bool = False) -> None:
        name = tool.entry.tool_name
        if (
            load
            and self.loaded_limit
            and name not in self._loaded
            and name not in self._static_names
        ):
            self._loaded[name] = self._generation(tool)
        if name in self._loaded:
            self._lru.pop(name, None)
            self._lru[name] = None
        while len(self._loaded) > self.loaded_limit:
            oldest, _ = self._lru.popitem(last=False)
            self._loaded.pop(oldest)

    def drain_audit(self) -> list[dict[str, Any]]:
        """交给本轮 ActionChain 元数据记录包装与目标调用，不包含凭据或参数。"""
        rows, self._audit = self._audit, []
        return rows

    async def _visible_unbound(self) -> dict[str, Any]:
        """扫描当前 Agent 实例快照里「可见但未绑定」的授予成员。

        数据源是实例快照 ``agent_instances.members[].axes``（绑定轴的权威）：
        只保留 ``visible=true`` 且 ``bind=false`` 的工具成员（operation /
        mcp；skill 是内容，走 ``load_skill``）。候选仍与关系库授权目录交集，
        保证搜到的名字当前可被 ``execute_tool`` / ``bind_member`` 使用；
        已绑定成员已在模型上下文里，不进搜索结果。

        Returns:
            ``{"status", "data", "reason"}``；状态为 ``ok`` / ``empty`` /
            ``unavailable`` / ``not_found`` / ``error``，供模型直接阅读。
        """
        reader = self._member_snapshot
        if reader is None:
            return {
                "status": "unavailable",
                "data": [],
                "reason": (
                    "Agent instance store is not wired into this deployment; "
                    "member axes cannot be read"
                ),
            }
        try:
            members = await reader()
        except RuntimeError as error:
            return {"status": "unavailable", "data": [], "reason": str(error)}
        except Exception:  # noqa: BLE001 — 读失败不伪装成空结果，交日志定位
            logger.exception("Agent instance member snapshot read failed")
            return {
                "status": "error",
                "data": [],
                "reason": "Member snapshot read failed; check runtime logs",
            }
        if members is None:
            return {
                "status": "not_found",
                "data": [],
                "reason": "Agent instance snapshot not found for this Agent",
            }
        catalog = await self._catalog()
        granted = {tool.full_name: tool for tool in catalog.tools}
        rows: list[dict[str, Any]] = []
        for member in members:
            if member.type == "skill":
                continue
            if not member.axes.visible or member.axes.bind:
                continue
            tool = granted.get(member.member)
            if tool is None or tool.entry.tool_name in RESERVED_TOOL_NAMES:
                continue
            rows.append(
                {
                    "name": tool.entry.tool_name,
                    "member": member.member,
                    "package": tool.entry.package,
                    "title": str(member.data.get("title") or ""),
                    "description": str(member.data.get("description") or ""),
                    "available": bool(tool.entry.available),
                }
            )
        rows.sort(key=lambda row: row["name"])
        return {
            "status": "ok" if rows else "empty",
            "data": rows,
            "reason": "" if rows else "No visible unbound members",
        }

    async def invoke(
        self, name: str, request: BaseModel, call: OperationCall, services: Any
    ) -> ActionResult:
        """三个元工具只消费当前目录；目标仍经原执行器接纳、审批和执行。"""
        try:
            self.validate_call(call)
            catalog = await self._catalog()
            wrapper = next((tool for tool in catalog.tools if tool.entry.tool_name == name), None)
            if (
                wrapper is None
                or not wrapper.entry.available
                or self._ability(wrapper) is None
                or self._ability(wrapper).member_reference != call.member
            ):
                return _failure("Meta-tool is no longer granted; refresh the tool list")
            self._audit.append(
                {"kind": "meta.call", "name": name, "tool_call_id": call.tool_call_id}
            )
            if name == "search_tools":
                return ActionResult(ActionOutcome.SUCCESS, await self._visible_unbound())
            if name == "bind_member" or name == "unbind_member":
                bound, error = await self.set_member_bound(request.name, bind=name == "bind_member")
                if not bound:
                    return _failure(error)
                return ActionResult(
                    ActionOutcome.SUCCESS,
                    {
                        "name": request.name,
                        "bound": await self.bound_members(),
                    },
                )
            target = next(
                (
                    tool
                    for tool in catalog.tools
                    if tool.entry.tool_name == request.name
                    and tool.entry.tool_name not in RESERVED_TOOL_NAMES
                ),
                None,
            )
            if target is None:
                return _failure(
                    "Tool not found in the current grant and selection; use search_tools"
                )
            ability = self._ability(target)
            available = target.entry.available and ability is not None
            if name == "describe_tool":
                if available:
                    self._touch(target, load=True)
                return ActionResult(
                    ActionOutcome.SUCCESS,
                    {
                        "name": target.entry.tool_name,
                        "package": target.entry.package,
                        "description": target.description,
                        "input_schema": target.input_schema,
                        "output_schema": target.output_schema or {},
                        "effects": list(target.effects),
                        "available": available,
                        "skills": list(target.skills),
                    },
                )
            if not available:
                return _failure(
                    "Tool is unavailable; restore its backend or rematerialize this Agent"
                )
            if self.executor is None:
                return _failure("Target executor is not wired")
            self._touch(target)
            routed = replace(call, member=ability.member_reference, arguments=request.arguments)
            result = await self.executor.execute_routed(ability, routed, services)
            self._audit.append(
                {
                    "kind": "tool.call",
                    "name": target.entry.tool_name,
                    "member": asdict(routed.member),
                    "tool_call_id": call.tool_call_id,
                    "outcome": result.outcome.value,
                }
            )
            return result
        except AccessError:
            return _failure("Tool surface access denied; check the current Agent/run and grants")
        except Exception:
            logger.exception("Tool surface invocation failed: %s", name)
            return _failure("Tool call failed; check the target backend and runtime logs")

    async def run_script(self, call: OperationCall) -> ActionResult:
        """复用已有脚本运行器；受信身份由本次装配固定。"""
        if not self.scripts_enabled:
            return _failure("Script execution is unavailable under permission authority v2")
        try:
            self.validate_call(call)
            request = ScriptInput.model_validate(call.arguments)
        except AccessError, ValueError:
            return _failure("Invalid script request or stale Agent/run")
        result = await execute_run_script(
            store=self.store,
            actor=AccessIdentity(self.store.scope_id, self.agent, self.run),
            agent=self.agent,
            source=self.source,
            script=request.script,
            arguments=request.arguments,
            tool_call_id=call.tool_call_id,
            directory=self._directory,
            working_dir=request.working_dir,
            ceiling=self._ceiling,
        )
        self._audit.append(
            {
                "kind": "script.call",
                "script": request.script,
                "tool_call_id": call.tool_call_id,
                "outcome": result.outcome.value,
            }
        )
        return result

    async def close(self) -> None:
        """运行结束时释放加载状态，旧对象永久停止接纳。"""
        self.closed = True
        self._loaded.clear()
        self._static_names.clear()
        self._lru.clear()
        self._audit.clear()


class ScriptInput(BaseModel):
    """脚本入口只接受模型地址和 JSON 对象参数。"""

    model_config = ConfigDict(extra="forbid")
    script: str = Field(description="Registered skills/<skill>/scripts/<key> address.")
    working_dir: str | None = Field(default=None, description="One-time working directory.")
    arguments: dict[str, Any] = Field(
        description="JSON object passed to the registered Python script."
    )


class RunScriptTool(Ability):
    """独立脚本入口，不是 core Operation，也不能被 execute_tool 路由。"""

    def __init__(self, surface: ToolSurfaceRuntime) -> None:
        self.surface = surface

    @property
    def name(self) -> str:
        """返回独立入口的固定名称。"""
        return "run_script"

    def bind_tool(self) -> dict[str, Any]:
        """返回脚本工具的模型契约。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": "Run a registered Python script from a granted Skill.",
                "parameters": ScriptInput.model_json_schema(),
            },
        }

    def get_hooks(self) -> list[Any]:
        """脚本授权由已有运行器负责，不借用 shell 的审批。"""
        return []

    async def execute(self, call: OperationCall, services: Any) -> ActionResult:
        """将调用与结果留在普通 tool-result 通路。"""
        return await self.surface.run_script(call)
