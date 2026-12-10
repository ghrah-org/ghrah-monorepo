"""把 Ability 定义的可授予成员接到 Core 的授权和运行时。"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from ghrah.ability.builtin.fs_tools import WORKSPACE_READ_TOOLS, FilesystemTools
from ghrah.ability.content import names, read_skill
from ghrah.ability.records import AbilityPackage, ToolHandler, ToolRef, ToolSpec
from ghrah.agents.ask import ASK
from ghrah.agents.managed_effects import DIRECTED_SEND
from ghrah.agents.workspace_approval import WORKSPACE_SHELL, WORKSPACE_WRITE
from ghrah.core import Core
from ghrah.errors import CoreError

from .groups import conversation_member, grantable_operations, package_groups
from .installed_runtime import InstalledRuntime
from .profile import profile
from .sources import PackageVersion, capture_packages

if TYPE_CHECKING:
    from ghrah.ability.access import ToolPlanner
    from ghrah.mcp.runtime import McpTools

type BuiltinHandlers = Callable[[Core, "AbilityLibrary"], Mapping[ToolRef, ToolHandler]]
_MANAGED_BUILTINS = (
    ToolRef("ghrah.core", "0.1.0", "session_info"),
    ASK,
    *WORKSPACE_READ_TOOLS,
    DIRECTED_SEND,
    WORKSPACE_WRITE,
    WORKSPACE_SHELL,
)


class AbilityLibrary:
    """提供一个安装根的已捕获包组及当前可装配成员。"""

    def __init__(
        self,
        core: Core,
        root: Path | None,
        builtin_handlers: BuiltinHandlers,
        *,
        filesystem: FilesystemTools | None = None,
        mcp: McpTools | None = None,
        shell: Callable[[Core, ToolRef, dict], ToolHandler] | None = None,
        shell_planner: ToolPlanner | None = None,
        builtin_packages: frozenset[str] | None = None,
    ) -> None:
        self._core = core
        self._root = root
        self._runtime = InstalledRuntime(lambda agent: core.agents.get(agent).name)
        self._builtin = builtin_handlers(core, self)
        self._filesystem = filesystem
        self._mcp = mcp
        self._shell = shell
        self._shell_planner = shell_planner
        self._builtin_packages = builtin_packages
        self._available = False
        self._rows: dict[tuple[str, str], PackageVersion] = {}
        self.reload()

    def close(self) -> None:
        """撤销这个安装根发布的执行器并卸载已经加载的模块。"""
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
        loaded = {}
        for row in rows:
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
        # 安装件可以覆盖同名同版本的内核件，来源须和成员标识一起核验。
        declared = {
            ref
            for ref in _MANAGED_BUILTINS
            if (row := loaded.get((ref.package, ref.version))) is not None
            and row.origin == "builtin"
            and row.problem is None
            and row.definition is not None
            and ref.member in row.definition.operations
        }
        workspace_reads = self._filesystem.managed_read_tools() if self._filesystem else ()
        readonly = tuple(
            ref
            for ref in (ToolRef("ghrah.core", "0.1.0", "session_info"), ASK, *workspace_reads)
            if ref in declared
        )
        planners = {
            ref: planner
            for ref, planner in (
                (WORKSPACE_WRITE, self._filesystem.write_planner if self._filesystem else None),
                (WORKSPACE_SHELL, self._shell_planner),
            )
            if planner and ref in declared
        }
        self._core.abilities.replace_package_members(
            handlers,
            skills,
            conversations=conversations,
            readonly=readonly,
            managed_effects=(DIRECTED_SEND,) if DIRECTED_SEND in declared else (),
            managed_planners=planners,
            managed_declarations=declared,
        )
        changed = (self._available, self._rows) != (available, loaded)
        self._available = available
        self._rows = loaded
        return changed

    def groups(self) -> dict:
        """读取旧版发行版范围的完整包组。"""
        return package_groups(self._available, self._rows.values())

    def member(self, ref: ToolRef) -> dict:
        """读取一条包含 Operation、MCP 或 Skill 数据的旧版成员记录。"""
        row = self._rows.get((ref.package, ref.version))
        if row and row.definition:
            ability_type = "kernel" if row.origin == "builtin" else "external"
            for member in row.definition.to_members(ability_type=ability_type):
                if member.key == ref.member:
                    result = member.to_wire()
                    result["executable"] = self._core.abilities.executable(ref)
                    result["conversation"] = self._core.abilities.conversation_available(ref)
                    result["available"] = (
                        result["executable"]
                        or result["conversation"]
                        or self._core.abilities.skill_available(ref)
                    )
                    result["registered"] = self._core.abilities.catalog.has_member(ref)
                    return result
        raise CoreError("NOT_FOUND", "能力成员不存在")

    def profile(self, package: str, version: str) -> dict:
        """返回指定版本的来源、快照健康和文件校验。"""
        row = self._rows.get((package, version))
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

    def member_status(self, ref: ToolRef, agent_id: str | None = None) -> str | None:
        """返回已装配且满足当前 Agent 条件的成员类型。"""
        row = self._rows.get((ref.package, ref.version))
        if row is None or row.problem is not None:
            return None
        if self._core.abilities.executable(ref):
            if (
                ref.package == "ghrah.fs"
                and self._filesystem
                and not self._filesystem.supports(ref.member, agent_id)
            ):
                return None
            operation = row.definition.operations.get(ref.member) if row.definition else None
            return "mcp" if operation and operation.mcp else "operation"
        if self._core.abilities.skill_available(ref):
            return "skill"
        if self._core.abilities.conversation_available(ref):
            return "conversation"
        return None

    def configuration_kind(self, ref: ToolRef, agent_id: str | None = None) -> str | None:
        """读取可配置的成员类型，保留有效受管声明及其绑定。"""
        if self._core.abilities.managed_declarable(ref):
            return "operation"
        return self.member_status(ref, agent_id)

    def template_candidate(self, ref: ToolRef) -> dict | None:
        """查询模板可保存的成员及其授予前置条件。"""
        row = self._rows.get((ref.package, ref.version))
        kind = self.member_status(ref)
        if ref.package == "ghrah.fs":
            requirement = FilesystemTools.template_requirement(ref.member)
            if (
                requirement is not None
                and row is not None
                and row.origin == "builtin"
                and row.problem is None
                and ref.member in grantable_operations(row)
            ):
                return {
                    "kind": "operation",
                    "executable": kind == "operation",
                    "requirement": requirement,
                }
        if kind == "conversation":
            return {"kind": "operation", "executable": False, "requirement": "conversation_model"}
        if kind is None and self._core.abilities.managed_declarable(ref):
            return {"kind": "operation", "executable": False}
        if kind is None:
            return None
        return {"kind": kind, "executable": kind != "skill"}

    def _register(
        self, row: PackageVersion, handlers: dict[ToolRef, ToolHandler], skills: set[ToolRef]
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
        for key in grantable:
            ref = ToolRef(row.full_name, row.version, key)
            op = definition.operations[key]
            if row.origin == "builtin":
                handler = self._builtin.get(ref)
                if row.full_name == "ghrah.fs" and self._filesystem is not None:
                    handler = self._filesystem.handler(self._core, ref, op.input_schema)
                if row.full_name == "ghrah.shell" and key == "execute_command" and self._shell:
                    handler = self._shell(self._core, ref, op.input_schema)
            elif op.mcp is not None:
                handler = self._mcp.handler(self._core, ref, row, op) if self._mcp else None
            else:
                handler = self._runtime.handler(row, key, op)
            if handler is not None:
                handlers[ref] = handler
        skills.update(ToolRef(row.full_name, row.version, key) for key in definition.skills)
