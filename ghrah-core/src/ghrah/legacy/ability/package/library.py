"""把 Ability 定义的可授予成员接到 Core 的授权和运行时。"""

import os
import re
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ghrah.builtin_abilities.core_host import BRANCH_INFO, CORE_PRINCIPAL, CoreHost
from ghrah.legacy.ability.content import names, read_script_source, read_skill
from ghrah.legacy.ability.execution.invocation import HostInvocation
from ghrah.legacy.ability.execution.skill_process import run_script_process
from ghrah.legacy.ability.execution.trust import ExecutablePin, ScriptPin
from ghrah.legacy.ability.records import AbilityPackage, JsonValue, ToolHandler, ToolRef, ToolSpec
from ghrah.legacy.ability.system_entries import (
    END_TASK,
    READ_PAYLOAD,
    RECALL_CONTEXT,
    SYSTEM_ENTRIES,
    TRANSACTIONAL_ACTIONS,
    exact_ref,
)
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.managed_effects import DIRECTED_SEND
from ghrah.legacy.agents.service.ask import ASK
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError

from .groups import conversation_member, grantable_operations, package_groups
from .host import PackageHosts
from .installed_runtime import InstalledRuntime
from .member import MemberType
from .profile import profile
from .sources import PackageVersion, capture_packages

if TYPE_CHECKING:
    from ghrah.legacy.mcp.runtime import McpTools

type BuiltinHandlers = Callable[[Core, "AbilityLibrary"], Mapping[ToolRef, ToolHandler]]
_MANAGED_BUILTINS = (
    BRANCH_INFO,
    READ_PAYLOAD,
    ASK,
    *SYSTEM_ENTRIES,
    DIRECTED_SEND,
    END_TASK,
)


@dataclass(frozen=True, slots=True)
class MemberState:
    """以捕获的定义为准，分别描述配置资格、受管声明和执行入口。"""

    kind: MemberType
    member_source: str
    problem: str | None
    registered: bool
    grantable: bool
    has_tool_entry: bool
    declarable: bool
    bindable: bool
    executable: bool
    managed_executor_registered: bool
    available: bool
    conversation: bool
    requirement: str | None = None


class AbilityLibrary:
    """提供一个安装根的已捕获包组及当前可装配成员。"""

    def __init__(
        self,
        core: Core,
        root: Path | None,
        builtin_handlers: BuiltinHandlers,
        *,
        mcp: McpTools | None = None,
        builtin_packages: frozenset[str] | None = None,
        python_readonly: frozenset[ExecutablePin] = frozenset(),
        scripts: frozenset[ScriptPin] = frozenset(),
    ) -> None:
        self._core = core
        self._root = root
        self._runtime = InstalledRuntime(lambda agent: core.agents.get(agent).name, python_readonly)
        self._packages = PackageHosts(core, self._runtime, mcp)
        self._script_pins = scripts
        self._builtin = builtin_handlers(core, self)
        self._host = CoreHost(self._builtin, self._run_script)
        self._mcp = mcp
        self._builtin_packages = builtin_packages
        self._available = False
        self._rows: dict[tuple[str, str], PackageVersion] = {}
        # 首次同步可能只挂载了部分宿主，构造失败时只撤回自己获得的实例。
        with ExitStack() as cleanup:
            cleanup.callback(self._runtime.close)
            cleanup.callback(self._host.close, core.abilities.registry)
            cleanup.callback(self._packages.close)
            self.reload()
            cleanup.pop_all()

    def close(self) -> None:
        """撤销这个安装根发布的执行器并卸载已经加载的模块。"""
        self._packages.close()
        self._host.close(self._core.abilities.registry)
        self._core.abilities.replace_package_members({}, ())
        self._runtime.close()

    def reload(self, *, refresh_connections: bool = False) -> bool:
        """重新捕获包组，版本冲突和不完整安装留在目录供诊断。"""
        if refresh_connections and self._mcp is not None:
            return self._mcp.reconfigure(self._load)
        return self._load()

    def _load(self) -> bool:
        available, rows = capture_packages(self._root)
        handlers: dict[ToolRef, ToolHandler] = {}
        skills: set[ToolRef] = set()
        skill_documents: dict[ToolRef, str] = {}
        components = {
            (row.full_name, row.version): row for row in self._core.abilities.registry.versions()
        }
        loaded = {}
        for row in rows:
            if (row.full_name, row.version) in components:
                continue
            if (
                row.origin == "builtin"
                and self._builtin_packages is not None
                and row.full_name not in self._builtin_packages
            ):
                continue
            try:
                self._register(row, handlers, skills)
            except CoreError as exc:
                if exc.code == "ABILITY_VERSION_CONFLICT":
                    row = replace(row, problem="definition_changed")
                elif row.origin == "installed" and exc.code in {
                    "INVALID_ARGUMENT",
                    "INVALID_TOOL_JSON",
                    "TOOL_PAYLOAD_TOO_LARGE",
                }:
                    row = replace(row, problem="definition_unreadable")
                else:
                    raise
            loaded[row.full_name, row.version] = row
        conversations = (
            ToolRef(row.full_name, row.version, "conversation")
            for row in loaded.values()
            if row.problem is None
            and row.definition
            and "conversation" in row.definition.operations
            and conversation_member(row, "conversation")
        )
        declared = {
            ref
            for ref in _MANAGED_BUILTINS
            if (row := loaded.get((ref.package, ref.version))) is not None
            and row.origin == "builtin"
            and row.problem is None
            and row.definition is not None
            and ref.member in row.definition.operations
        }
        readonly = tuple(
            ref for ref in _MANAGED_BUILTINS if ref in declared and ref != DIRECTED_SEND
        )
        for row in loaded.values():
            if row.problem is not None or row.definition is None or row.digest is None:
                continue
            for name, skill in row.definition.skills.items():
                ref = ToolRef(row.full_name, row.version, name)
                if ref in skills:
                    skill_documents[ref] = read_skill(row, ref, skill, None)["content"]
        scripts = self._script_keys(loaded)
        self._host.sync(self._core.abilities.registry, loaded, declared, scripts=bool(scripts))
        packages_changed, declarations = self._packages.sync(loaded, handlers)
        self._core.abilities.replace_package_members(
            handlers,
            skills,
            conversations=conversations,
            readonly=readonly,
            managed_effects=(DIRECTED_SEND,) if DIRECTED_SEND in declared else (),
            managed_declarations=declared | declarations,
            skill_scripts=scripts,
            skill_documents=skill_documents,
            transactional_actions=declared.intersection(TRANSACTIONAL_ACTIONS),
        )
        changed = (self._available, self._rows) != (available, loaded)
        self._available = available
        self._rows = loaded
        return changed or packages_changed

    def groups(self) -> dict:
        """在包组读面逐版本标明提供方，保留尚未交付定义的受托宿主。"""
        registry = self._core.abilities.registry
        components = registry.versions()
        rows = {**self._rows, **{(row.full_name, row.version): row for row in components}}
        groups = package_groups(self._available, rows.values())
        hosts = registry.component_hosts()
        for group in groups["groups"]:
            for version in group["versions"]:
                policy = registry.component_policy(group["full_name"], version["version"])
                if policy is not None:
                    version.update(policy)
                    continue
                kind = version["origin"]
                owner = CORE_PRINCIPAL if kind == "builtin" else "local:package"
                hosts.setdefault(owner, {"principal": owner, "kind": kind})
                version["host"] = owner
        return {**groups, "hosts": list(hosts.values())}

    def _version(self, package: str, version: str) -> PackageVersion | None:
        return self._core.abilities.registry.version(package, version) or self._rows.get(
            (package, version)
        )

    def state(self, ref: ToolRef) -> MemberState | None:
        """读取精确成员的定义和装配状态，包括离线或捕获失败的版本。"""
        row = self._version(ref.package, ref.version)
        if row is None or row.definition is None:
            return None
        op = row.definition.operations.get(ref.member)
        if op is None and ref.member not in row.definition.skills:
            return None
        access = self._core.abilities
        registered = access.catalog.has_member(ref)
        healthy = (
            registered
            and row.problem is None
            and row.digest is not None
            and access.registry.permitted(ref)
        )
        conversation = healthy and access.conversation_available(ref)
        has_tool_entry = op is not None and op.expose
        executable = healthy and access.executor_registered(ref)
        declarable = healthy and has_tool_entry and access.managed_declarable(ref)
        return MemberState(
            kind="operation" if op is not None else "skill",
            member_source="mcp" if op is not None and op.mcp is not None else row.origin,
            problem=row.problem,
            registered=registered,
            grantable=healthy and (op is None or has_tool_entry or conversation),
            has_tool_entry=has_tool_entry,
            declarable=declarable,
            bindable=has_tool_entry and ref not in SYSTEM_ENTRIES and (declarable or executable),
            executable=executable,
            managed_executor_registered=healthy and access.trusted_managed(ref),
            available=healthy and (executable or conversation or access.skill_available(ref)),
            conversation=conversation,
            requirement=(
                "conversation_model"
                if conversation
                else "branch_context"
                if ref == RECALL_CONTEXT
                else None
            ),
        )

    def member_versions(self, package: str, member: str) -> list[str]:
        """列出同一能力包中仍包含指定成员的全部版本，按新版本优先。"""
        components = self._core.abilities.component_tools.versions()
        rows = {**self._rows, **{(row.full_name, row.version): row for row in components}}
        versions = [
            version
            for name, version in rows
            if name == package
            and self.template_candidate(ToolRef(package, version, member)) is not None
        ]
        return sorted(
            set(versions),
            key=lambda value: tuple(
                (0, int(part)) if part.isdigit() else (1, part)
                for part in re.split(r"(\d+)", value)
            ),
            reverse=True,
        )

    def member(self, ref: ToolRef) -> dict:
        """读取管理目录的精确成员定义和当前装配状态。"""
        row = self._version(ref.package, ref.version)
        state = self.state(ref)
        if row and row.definition and state is not None:
            ability_type = "kernel" if row.origin == "builtin" else "external"
            for member in row.definition.to_members(ability_type=ability_type):
                if member.key == ref.member:
                    fields = asdict(state)
                    fields.pop("kind")
                    return {**member.to_wire(), **fields, "ref": asdict(ref)}
        raise CoreError("NOT_FOUND", "能力成员不存在")

    def profile(self, package: str, version: str) -> dict:
        """返回指定版本的来源、快照健康和文件校验。"""
        row = self._version(package, version)
        if row is None:
            raise CoreError("NOT_FOUND", "能力包版本不存在")
        return profile(row)

    def skill(self, agent_id: str, ref: ToolRef, path: str | None = None) -> dict:
        """读取 Agent 获授权的技能正文或声明的文本附件。"""
        if (
            not self._core.abilities.skill_available(ref)
            or not self._core.abilities.explain(agent_id, ref).allowed
        ):
            raise CoreError("ABILITY_DENIED", "该 Agent 未获授权读取此技能")
        row = self._rows[(ref.package, ref.version)]
        assert row.definition is not None
        return read_skill(row, ref, row.definition.skills[ref.member], path)

    def resolve_skill(self, agent_id: str, name: str, path: str | None = None) -> dict:
        """从 Agent 获授的版本中定位旧版技能名或正文地址。"""
        name = name.strip().removeprefix("read:").strip()
        matches = []
        for ref in self._core.abilities.granted_members(agent_id):
            if not self._core.abilities.skill_available(ref):
                continue
            row = self._rows[(ref.package, ref.version)]
            assert row.definition is not None
            if name in names(row, ref, row.definition.skills[ref.member]):
                matches.append(ref)
        if len(matches) != 1:
            raise CoreError("ABILITY_DENIED", "没有唯一获授权的技能")
        return self.skill(agent_id, matches[0], path)

    def member_status(self, ref: ToolRef, agent_id: str | None = None) -> MemberType | None:
        """返回可授权成员类型。给定 Agent 时核对实时有效授权。"""
        state = self.state(ref)
        if state is None or not state.grantable:
            return None
        if agent_id is not None and not self._core.abilities.explain(agent_id, ref).allowed:
            return None
        return state.kind

    def template_candidate(self, ref: ToolRef) -> dict | None:
        """查询模板可保存的成员及其授予前置条件。"""
        state = self.state(ref)
        if (
            state is None
            or not state.grantable
            or not (state.available or state.declarable or state.member_source == "mcp")
        ):
            return None
        result = asdict(state)
        if state.conversation:
            result["requirement"] = "conversation_model"
        return result

    def _register(
        self,
        row: PackageVersion,
        handlers: dict[ToolRef, ToolHandler],
        skills: set[ToolRef],
    ) -> None:
        definition = row.definition
        if definition is None or row.problem is not None or row.digest is None:
            return
        grantable = grantable_operations(row)
        specs = [
            ToolSpec(
                key, definition.operations[key].description, definition.operations[key].input_schema
            )
            for key in grantable
        ]
        specs.extend(ToolSpec(key, skill.description) for key, skill in definition.skills.items())
        if not specs:
            return
        self._core.abilities.catalog.install(
            AbilityPackage(row.full_name, row.version, tuple(specs)),
            digest=row.digest,
            previously_omitted=("conversation", "end_task")
            if row.origin == "builtin" and row.full_name == "ghrah.core"
            else (),
        )
        if row.origin == "builtin":
            for key in grantable:
                ref = ToolRef(row.full_name, row.version, key)
                if handler := self._builtin.get(ref):
                    handlers[ref] = handler
        skills.update(ToolRef(row.full_name, row.version, key) for key in definition.skills)

    def _script_keys(
        self, rows: Mapping[tuple[str, str], PackageVersion]
    ) -> dict[ToolRef, tuple[str, ...]]:
        enabled: dict[ToolRef, set[str]] = {}
        if os.name != "posix":
            return {}
        for pin in self._script_pins:
            ref = pin.skill.ref
            row = rows.get((ref.package, ref.version))
            if row is None or row.problem or row.digest != pin.skill.digest or not row.definition:
                continue
            if (skill := row.definition.skills.get(ref.member)) and pin.script in skill.scripts:
                enabled.setdefault(ref, set()).add(pin.script)
        return {ref: tuple(sorted(keys)) for ref, keys in enabled.items()}

    async def _run_script(
        self, run: AgentRun, arguments: dict[str, JsonValue], invocation: HostInvocation
    ) -> JsonValue:
        ref = exact_ref(arguments["ref"])
        script, parameters = arguments["script"], arguments["arguments"]
        assert isinstance(script, str) and isinstance(parameters, dict)
        access = self._core.abilities
        if script not in access.skill_scripts(ref) or not access.explain(run.agent_id, ref).allowed:
            raise CoreError("ABILITY_DENIED", "没有该 Skill 脚本的有效执行许可")
        invocation.authorize()
        row = self._rows[(ref.package, ref.version)]
        assert row.definition is not None
        source = read_script_source(row, row.definition.skills[ref.member], script)
        return await run_script_process(source, parameters, invocation)
