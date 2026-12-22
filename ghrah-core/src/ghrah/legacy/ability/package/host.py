"""在 Core 进程内按安装版本承载已核准的 Operation。"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

from ghrah.legacy.ability.declarations import package_principal
from ghrah.legacy.ability.execution.invocation import HostInvocation, SdkInvocation, SourceTool
from ghrah.legacy.ability.host import HostCall, HostOffer
from ghrah.legacy.ability.records import JsonValue, ToolHandler, ToolRef
from ghrah.legacy.ability.registry import ExecutorInstance
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.errors import CoreError

from .installed_runtime import InstalledRuntime
from .sources import PackageVersion

if TYPE_CHECKING:
    from ghrah.legacy.core import Core
    from ghrah.legacy.mcp.runtime import ConnectionSnapshot, McpTools


@dataclass(frozen=True, slots=True)
class PackageRevision:
    """按包内容与可用成员比较供给，忽略重扫产生的新回调对象。"""

    digest: str
    offer: HostOffer
    connection: ConnectionSnapshot | None = field(repr=False)


class PackageHost:
    """单个安装版本的受信适配器，装配时不导入 Python 源文件。"""

    def __init__(
        self, row: PackageVersion, runtime: InstalledRuntime, core: Core, mcp: McpTools | None
    ) -> None:
        if (
            row.origin != "installed"
            or row.problem
            or row.lock_state != "ok"
            or not row.digest
            or not row.definition
        ):
            raise CoreError("ACCESS_DENIED", "包宿主要求已核验的安装版本")
        self.principal = package_principal(row)
        self._sources: dict[ToolRef, SourceTool] = {}
        connection = None
        declared = set()
        for key, op in sorted(row.definition.operations.items()):
            if not op.expose:
                continue
            ref = ToolRef(row.full_name, row.version, key)
            if op.mcp is None:
                source = runtime.handler(row, ref, op)
            else:
                if mcp is None or not mcp.permits(op):
                    continue
                # 连接暂时离线时保留已授予的声明，不能伪装成在线执行端。
                declared.add(ref)
                bound = mcp.bind(core, ref, row, op)
                if bound is None:
                    continue
                connection, source = bound
            if source is not None:
                self._sources[ref] = source
                declared.add(ref)
        self.declared = frozenset(declared)
        self.revision = PackageRevision(
            row.digest, HostOffer("ghrah.core.package/v1", tuple(self._sources)), connection
        )

    def describe(self) -> HostOffer:
        """返回通过部署许可检查且可以派发的成员。"""
        return self.revision.offer

    async def invoke(self, call: HostCall) -> JsonValue:
        """把原始工具编号、受信地址和授权复核交给安装来源。"""
        source = self._sources.get(call.ref)
        if source is None or call.approval is not None or not call.tool_call_id:
            raise CoreError("ABILITY_DENIED", "包调用缺少已核准的入口或原调用编号")
        call.authorize()
        run = AgentRun(call.address.agent_id, call.address.instance_id)
        return await source(
            run, call.arguments, HostInvocation(call.tool_call_id, call.address, call.authorize)
        )

    def sdk_handler(self, core: Core, ref: ToolRef) -> ToolHandler:
        """使本地 SDK 与受管调用复用同一来源及撤回边界，SDK 不伪造模型地址。"""
        access = core.abilities
        source = self._sources[ref]

        async def invoke(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
            route = access.registry.resolve(ref)

            def authorize() -> None:
                if route.host is not self or access.registry.resolve(ref) is not route:
                    raise CoreError("TOOL_UNAVAILABLE", "包执行器已撤回或替换")
                if (
                    core.agents.get(run.agent_id).instance_id != run.instance_id
                    or not access.explain(run.agent_id, ref).allowed
                ):
                    raise CoreError("ABILITY_DENIED", "包成员授权或实例已撤回")

            authorize()
            result = await source(run, arguments, SdkInvocation(uuid4().hex, authorize))
            authorize()
            return result

        return invoke


class PackageHosts:
    """随安装目录维护各自的宿主代次，同内容重扫保留原路由及撤回状态。"""

    def __init__(self, core: Core, runtime: InstalledRuntime, mcp: McpTools | None) -> None:
        self._core = core
        self._runtime = runtime
        self._mcp = mcp
        self._mounted: dict[str, tuple[ExecutorInstance, PackageHost]] = {}

    def close(self) -> None:
        """只释放本安装根曾接纳的精确实例和本地声明。"""
        for instance, _ in self._mounted.values():
            self._core.abilities.registry.remove_local(instance)
        self._mounted.clear()

    def sync(
        self,
        rows: Mapping[tuple[str, str], PackageVersion],
        handlers: dict[ToolRef, ToolHandler],
    ) -> tuple[bool, set[ToolRef]]:
        """先准备全部可执行版本，再同步切换变更的来源并生成 SDK 兼容入口。"""
        registry = self._core.abilities.registry
        declarations = set()
        pending = {}
        retained = {}
        for row in rows.values():
            if (
                row.origin != "installed"
                or row.problem
                or not row.definition
                or not row.definition.operations
            ):
                continue
            candidate = PackageHost(row, self._runtime, self._core, self._mcp)
            declarations.update(candidate.declared)
            if not candidate.describe().refs:
                continue
            name = candidate.principal
            current = self._mounted.get(name)
            if current and current[1].revision == candidate.revision:
                retained[name] = current
            else:
                pending[name] = candidate

        registry.declare_local(rows, {name: host.describe() for name, host in pending.items()})
        removed = self._mounted.keys() - retained.keys() - pending.keys()
        for name in removed:
            registry.remove_local(self._mounted[name][0])
        for name, host in pending.items():
            instance = registry.next_instance(name, "in-process")
            registry.admit(instance)
            registry.publish(instance, host, expected_revision=0)
            retained[name] = instance, host
        self._mounted = retained
        for _, host in retained.values():
            for ref in host.describe().refs:
                handlers[ref] = host.sdk_handler(self._core, ref)
        return bool(removed or pending), declarations
