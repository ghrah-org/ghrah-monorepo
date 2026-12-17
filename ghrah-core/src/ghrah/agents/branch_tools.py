"""解析分支策略，并固定显式覆盖使用的受管工具别名。"""

from dataclasses import asdict, dataclass

from ghrah.ability.access import AbilityAccess
from ghrah.ability.binding_policy import name_conflict
from ghrah.ability.records import MAX_MODEL_TOOLS, BoundTool, ToolRef, valid_model_tool_name
from ghrah.ability.system_entries import (
    EXECUTE_TOOL,
    LOAD_SKILL,
    RUN_SCRIPT,
    SYSTEM_ENTRIES,
    generic_target,
    system_binding,
)
from ghrah.agents.ask import ASK
from ghrah.agents.branch_configuration import BranchBinding, BranchConfiguration, BranchToolChoice
from ghrah.agents.turn_contracts import ToolEffect, ToolTarget
from ghrah.errors import CoreError


@dataclass(frozen=True, slots=True)
class BranchTool:
    """描述一个工具名及 Core 的声明决定。"""

    binding: BranchBinding
    tool: BoundTool | None
    reason: str | None
    source: str

    def wire(self, abilities: AbilityAccess) -> dict:
        """导出声明资格、定义和独立的执行器状态。"""
        return {
            **self.binding.model_dump(mode="json"),
            "declared": self.tool is not None,
            "reason": self.reason,
            "source": self.source,
            "definition_registered": abilities.catalog.has_member(self.binding.ref),
            "executor_registered": abilities.trusted_managed(self.binding.ref),
        }


@dataclass(frozen=True, slots=True)
class ResolvedTools:
    """从同一授权集合解析的模型声明及可达效果。"""

    rows: tuple[BranchTool, ...]
    managed: tuple[BoundTool, ...]
    legacy: tuple[BoundTool, ...]
    direct_targets: tuple[ToolTarget, ...]
    on_demand_targets: tuple[ToolTarget, ...]


def _binding(tool: BoundTool) -> BranchBinding:
    return BranchBinding(name=tool.name, ref=tool.ref, binding_id=tool.binding_id)


def tool_effect(abilities: AbilityAccess, ref: ToolRef) -> ToolEffect:
    """读取 Core 对工具当前效果类别的核定。"""
    if ref in (EXECUTE_TOOL, RUN_SCRIPT):
        return "dispatch"
    if ref == ASK:
        return "input"
    if abilities.component_tools.approval_kind(ref) is not None:
        return "approval"
    if abilities.trusted_managed_effect(ref):
        return "effect"
    return "read"


def _eligibility(
    abilities: AbilityAccess,
    binding: BranchBinding,
    current: BoundTool | None,
) -> str | None:
    """核定一个已绑定工具的声明资格，不再受分支覆盖策略影响。"""
    if current is None:
        return "BINDING_UNAVAILABLE"
    if current.ref != binding.ref or binding.binding_id not in (None, current.binding_id):
        return "BINDING_MISMATCH"
    if not valid_model_tool_name(binding.name):
        raise CoreError("INVALID_TOOL_SELECTION", f"绑定的工具名无效：{binding.name}")
    if not abilities.managed_declarable(binding.ref):
        return "TOOL_NOT_MANAGED"
    return None


def resolve_branch_tools(
    abilities: AbilityAccess, agent_id: str, config: BranchConfiguration, *, strict: bool = True
) -> ResolvedTools:
    """从实例当前绑定成员解析全部声明；运行路径严格，管理视图保留缺失诊断。"""
    current = {
        tool.name: tool for tool in abilities.authorized_tools(agent_id, strict=strict)
    }
    grants = abilities.granted_members(agent_id)
    entries: dict[str, BoundTool] = {}
    for ref in SYSTEM_ENTRIES:
        if ref not in grants:
            continue
        problem = abilities.member_problem(ref)
        if problem is not None:
            if strict:
                raise CoreError("BOUND_MEMBER_MISSING", f"绑定的能力成员缺失：{ref}（{problem}）")
            continue
        if not abilities.managed_declarable(ref):
            if strict:
                raise CoreError(
                    "BOUND_MEMBER_MISSING", f"绑定的能力成员缺失：{ref}（受管实现未装配）"
                )
            continue
        spec = abilities.catalog.tool_spec(ref)
        if spec is None:
            if strict:
                raise CoreError(
                    "BOUND_MEMBER_MISSING", f"绑定的能力成员缺失：{ref}（能力定义不存在）"
                )
            continue
        entries[ref.member] = system_binding(ref, spec)

    rows = [BranchTool(_binding(tool), tool, None, "system") for tool in entries.values()]
    managed = list(entries.values())
    legacy: list[BoundTool] = []
    for tool in sorted(current.values(), key=lambda item: item.name):
        if tool.name in entries:
            if entries[tool.name].ref == tool.ref:
                continue
            raise CoreError("TOOL_NAME_CONFLICT", f"绑定工具名冲突：{tool.name}")
        binding = _binding(tool)
        reason = _eligibility(abilities, binding, tool)
        if reason == "TOOL_NOT_MANAGED":
            if not abilities.executable(tool.ref):
                if strict:
                    raise CoreError(
                        "BOUND_MEMBER_MISSING",
                        f"绑定的能力成员缺失：{tool.ref}（可执行实现未装配）",
                    )
                rows.append(BranchTool(binding, None, reason, "agent_default"))
                continue
        elif reason is not None:
            raise CoreError("BOUND_MEMBER_MISSING", f"绑定的能力成员缺失：{tool.ref}（{reason}）")
        else:
            if len(managed) >= MAX_MODEL_TOOLS:
                raise CoreError("TOOL_LIMIT_EXCEEDED", f"绑定工具数超过上限 {MAX_MODEL_TOOLS}")
            managed.append(tool)
        if abilities.executable(tool.ref):
            if len(legacy) >= MAX_MODEL_TOOLS:
                raise CoreError("TOOL_LIMIT_EXCEEDED", f"绑定工具数超过上限 {MAX_MODEL_TOOLS}")
            legacy.append(tool)
        rows.append(BranchTool(binding, tool if reason is None else None, reason, "agent_default"))
    if not strict:
        for binding in config.bindings:
            if binding.name in current or binding.name in entries:
                continue
            rows.append(BranchTool(binding, None, "BINDING_UNAVAILABLE", "agent_default"))
    reachable = []
    if EXECUTE_TOOL.member in entries:
        reachable.extend(
            ToolTarget(ref, tool_effect(abilities, ref))
            for ref in grants
            if generic_target(ref) and abilities.managed_declarable(ref)
        )
    if LOAD_SKILL.member in entries:
        reachable.extend(
            ToolTarget(ref, "skill") for ref in grants if abilities.skill_available(ref)
        )
    if RUN_SCRIPT.member in entries:
        reachable.extend(
            ToolTarget(ref, "script", script)
            for ref in grants
            for script in abilities.skill_scripts(ref)
        )
    return ResolvedTools(
        tuple(sorted(rows, key=lambda row: row.binding.name)),
        tuple(sorted(managed, key=lambda tool: tool.name)),
        tuple(legacy),
        tuple(ToolTarget(tool.ref, tool_effect(abilities, tool.ref)) for tool in managed),
        tuple(reachable),
    )


def _selectable_aliases(abilities: AbilityAccess, agent_id: str) -> dict[ToolRef, dict[str, str]]:
    aliases: dict[ToolRef, dict[str, str]] = {
        ref: {}
        for ref in abilities.granted_members(agent_id)
        if ref not in SYSTEM_ENTRIES and abilities.managed_declarable(ref)
    }
    for tool in abilities.authorized_tools(agent_id, strict=False):
        if tool.ref in aliases and valid_model_tool_name(tool.name):
            aliases[tool.ref][tool.name] = tool.binding_id
    return aliases


def tool_candidates(abilities: AbilityAccess, agent_id: str) -> list[dict]:
    """列出获授权且可声明的成员，包含尚未绑定和离线的工具。"""
    return [
        {
            "ref": asdict(ref),
            "aliases": list(aliases),
            "binding_ids": aliases,
            "executor_registered": abilities.trusted_managed(ref),
        }
        for ref, aliases in _selectable_aliases(abilities, agent_id).items()
    ]


def select_branch_tools(
    abilities: AbilityAccess,
    agent_id: str,
    configuration: BranchConfiguration,
    choices: list[BranchToolChoice],
) -> tuple[BranchConfiguration, bool]:
    """在分支写事务内补齐绑定并更新本分支的可选工具集合。"""
    aliases = _selectable_aliases(abilities, agent_id)
    preferred: dict[ToolRef, str] = {}
    for item in configuration.bindings:
        if item.name in aliases.get(item.ref, ()):
            preferred.setdefault(item.ref, item.name)

    selected: dict[str, BranchBinding] = {}
    changed = False
    for choice in choices:
        ref = choice.ref
        if not abilities.explain(agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "Agent 尚未获授该能力成员")
        if ref not in aliases:
            raise CoreError("INVALID_TOOL_SELECTION", "该能力成员不能声明为受管工具")
        names = aliases[ref]
        default = ref.member if not names or ref.member in names else next(iter(names))
        name = choice.name if choice.name is not None else preferred.get(ref, default)
        previous = selected.get(name)
        if previous is not None:
            if previous.ref != ref:
                raise name_conflict(name, ref, previous.ref)
            raise CoreError("INVALID_TOOL_SELECTION", "分支工具名重复")
        bound = abilities.bind_in_transaction(
            agent_id, name, ref, managed=True, agent_default=False
        )
        if choice.binding_id is not None and choice.binding_id != bound.binding_id:
            raise CoreError("INVALID_TOOL_SELECTION", f"工具 {name} 的绑定标识已改变")
        changed |= name not in names
        selected[name] = _binding(bound)

    refs = dict.fromkeys(ref for ref in configuration.abilities if ref not in aliases)
    refs.update(dict.fromkeys(binding.ref for binding in selected.values()))
    config = configuration.model_copy(
        update={
            "abilities": tuple(refs),
            "bindings": tuple(selected.values()),
            "tool_mode": "override",
        }
    )
    return config, changed


def pin_branch_bindings(
    abilities: AbilityAccess,
    agent_id: str,
    before: BranchConfiguration,
    after: BranchConfiguration,
) -> BranchConfiguration:
    """在首次写入覆盖时为工具名补齐持久绑定标识。"""
    if after.tool_mode != "override":
        return after
    old = {(item.name, item.ref): item for item in before.bindings}
    current = {
        (tool.name, tool.ref): tool
        for tool in abilities.authorized_tools(agent_id, strict=False)
    }
    bindings = []
    for binding in after.bindings:
        key = binding.name, binding.ref
        if binding.binding_id is None:
            if key in old and old[key].binding_id is not None:
                binding = old[key]
            elif key in current:
                binding = _binding(current[key])
        bindings.append(binding)
    return after.model_copy(update={"bindings": tuple(bindings)})


def validate_tool_selection(
    abilities: AbilityAccess,
    agent_id: str,
    before: BranchConfiguration,
    after: BranchConfiguration,
) -> None:
    """拒绝新增的无效工具选择，允许保留原有历史问题。"""
    if after.tool_mode != "override" or (
        before.tool_mode == after.tool_mode
        and (before.abilities, before.bindings) == (after.abilities, after.bindings)
    ):
        return
    previous = {
        (row.binding, row.reason)
        for row in resolve_branch_tools(abilities, agent_id, before, strict=False).rows
    }
    for row in resolve_branch_tools(abilities, agent_id, after, strict=False).rows:
        if (
            row.reason is not None
            and row.reason not in ("TOOL_NOT_SELECTED", "TOOL_NOT_MANAGED", "TOOL_LIMIT")
            and (row.binding, row.reason) not in previous
        ):
            raise CoreError("INVALID_TOOL_SELECTION", f"工具 {row.binding.name}：{row.reason}")
