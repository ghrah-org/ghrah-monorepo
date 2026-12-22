"""在一个受信 Subject 服务内组合多个宿主并发布完整成员集合。"""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass

from ghrah.executor_registry import ACTION, EXECUTE, PLAN, fields, tool_ref
from ghrah.legacy.ability.host import AbilityHost, HostCall, HostOffer
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan, DirectPlan
from ghrah.legacy.errors import CoreError
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

# 兼容已安装定义指纹和现有发行版的 Kernel 路径。
CONTRACT = "ghrah.subject.workspace-tools/v1"
SCHEME = {"name": "workspace-tools", "contract": CONTRACT, "actions": [EXECUTE, PLAN]}
REGISTRY = "/scheme/ability/default"
PUBLISH = "publish_executor"


@dataclass(frozen=True, slots=True, eq=False)
class HostRegistration:
    """本地宿主、计划类型和效果约定。效果成员须由宿主确认已发生效果后才返回成功。"""

    host: AbilityHost
    plan: Callable[[HostCall], dict] | None = None
    approvals: tuple[ToolRef, ...] = ()
    requests: tuple[ToolRef, ...] = ()
    effectful: tuple[ToolRef, ...] = ()

    def members(self, contract: str) -> tuple[ToolRef, ...]:
        """读取当前声明，拒绝不兼容的端点与含混的执行方式。"""
        offer = self.host.describe()
        if not isinstance(offer, HostOffer) or offer.contract != contract:
            raise CoreError("INVALID_ARGUMENT", "宿主契约与 Subject 执行端点不符")
        planned = (*self.approvals, *self.requests)
        if (
            not callable(getattr(self.host, "invoke", None))
            or (planned and not callable(self.plan))
            or len(set(planned)) != len(planned)
        ):
            raise CoreError("INVALID_ARGUMENT", "宿主执行方式无效")
        return offer.refs


@dataclass(frozen=True, slots=True, eq=False)
class _Route:
    owner: HostRegistration


class SubjectHosts:
    """同一实例只发布一份集合，按精确引用将请求交给所属宿主。"""

    def __init__(
        self,
        caller: KernelClient,
        core: str | None,
        contract: str,
        initial: tuple[HostRegistration, ...] = (),
    ) -> None:
        self._caller = caller
        self._core = Subject("ghrah", core, "service").ref if core is not None else None
        self._contract = contract
        self._lock = asyncio.Lock()
        self._domain: str | None = None
        self._revision = 0
        self._confirmed: tuple[ToolRef, ...] = ()
        self._pending: tuple[ToolRef, ...] | None = None
        self._started = False
        self._hosts = {item: item.members(contract) for item in initial}
        if len(self._hosts) != len(initial):
            raise CoreError("INVALID_ARGUMENT", "重复登记同一宿主")
        self._collect(self._hosts)
        self._routes: dict[ToolRef, _Route] = {}

    def permits(self, principal: str) -> bool:
        """执行端口仅接纳发行版选定的 Core 服务。"""
        return self._core == principal

    @staticmethod
    def _collect(
        hosts: dict[HostRegistration, tuple[ToolRef, ...]],
    ) -> dict[ToolRef, HostRegistration]:
        if len({id(item.host) for item in hosts}) != len(hosts):
            raise CoreError("INVALID_ARGUMENT", "重复登记同一宿主")
        routes = {}
        for item, refs in hosts.items():
            for ref in refs:
                if ref in routes:
                    raise CoreError("INVALID_ARGUMENT", "同一成员只能由一个宿主提供")
                routes[ref] = item
        return routes

    async def publish(self) -> ProviderResult:
        """响应管理器的首次发布或 Core 重启后的重新发布。"""
        async with self._lock:
            self._started = True
            return await self._replace(dict(self._hosts))

    async def register(self, item: HostRegistration) -> ProviderResult:
        """首次发布前先本地装配，之后接入新宿主会同步向 Core 发布。"""
        async with self._lock:
            if item in self._hosts:
                raise CoreError("INVALID_ARGUMENT", "重复登记同一宿主")
            return await self._replace({**self._hosts, item: item.members(self._contract)})

    async def update(self, item: HostRegistration) -> ProviderResult:
        """只重读指定宿主的声明，保留其他宿主上次确认的成员。"""
        async with self._lock:
            if item not in self._hosts:
                raise CoreError("STALE_REFERENCE", "宿主未登记或已撤回")
            return await self._replace({**self._hosts, item: item.members(self._contract)})

    async def withdraw(self, item: HostRegistration) -> ProviderResult:
        """仅撤回指定的本地宿主，立即停止向它派发新调用。"""
        async with self._lock:
            if item not in self._hosts:
                raise CoreError("STALE_REFERENCE", "宿主未登记或已撤回")
            remaining = dict(self._hosts)
            del remaining[item]
            return await self._replace(remaining)

    async def _reconcile(self, handle: str) -> None:
        """仅在上次回执不确定时核对本实例的供给，禁止覆盖未知的更新。"""
        result = await self._caller.call(
            handle, ACTION, {"contract": self._contract, "query": "publication"}
        )
        fields(result, "revision", "refs")
        revision = result["revision"]
        if type(revision) is not int or not isinstance(result["refs"], list):
            raise CoreError("INVALID_TOOL_OUTPUT", "Core 返回了无效的发布状态")
        refs = tuple(tool_ref(value) for value in result["refs"])
        if (revision, refs) not in (
            (self._revision, self._confirmed),
            (self._revision + 1, self._pending),
        ):
            raise CoreError("STALE_REFERENCE", "Core 发布状态与上次提交不符")
        self._revision, self._confirmed, self._pending = revision, refs, None

    async def _replace(self, hosts: dict[HostRegistration, tuple[ToolRef, ...]]) -> ProviderResult:
        owners = self._collect(hosts)
        # 缩减供给立即生效。即使发布失败，后续重发也不能恢复已撤销的执行权。
        self._hosts = {
            item: tuple(ref for ref in refs if owners.get(ref) is item)
            for item, refs in self._hosts.items()
            if item in hosts
        }
        self._routes = {
            ref: route for ref, route in self._routes.items() if owners.get(ref) is route.owner
        }
        if self._core is None or not self._started:
            self._hosts = hosts
            return ProviderResult({"changed": False}, "NO_EFFECT")
        receipt = await self._caller.open_receipt(REGISTRY, actions=[ACTION])
        handle = receipt["handle_id"]
        try:
            domain = receipt["domain_id"]
            if domain != self._domain:
                self._domain, self._revision = domain, 0
                self._routes = {}
                self._confirmed, self._pending = (), None
            if self._pending is not None:
                await self._reconcile(handle)
            payload = {
                "contract": self._contract,
                "refs": [asdict(ref) for ref in owners],
                "expected_revision": self._revision,
            }
            self._pending = tuple(owners)
            result = await self._caller.call(handle, ACTION, payload)
            fields(result, "revision", "changed")
            revision = result["revision"]
            if (
                type(result["changed"]) is not bool
                or type(revision) is not int
                or revision not in (self._revision, self._revision + 1)
            ):
                raise CoreError("INVALID_TOOL_OUTPUT", "Core 返回了无效的发布回执")
            self._revision, self._confirmed, self._pending = revision, self._pending, None
            self._hosts = hosts
            self._routes = {
                ref: self._routes.get(ref) or _Route(item) for ref, item in owners.items()
            }
            return ProviderResult(result, "NO_EFFECT")
        finally:
            with suppress(RemoteError, OSError):
                await self._caller.close(handle)

    async def invoke(self, context: ProviderContext, action: str, args: dict) -> ProviderResult:
        """按已确认的成员选择本地宿主，执行中不占用发布锁。"""
        domain = context.caller_domain_id
        if not self.permits(context.principal) or not domain or domain != self._domain:
            raise CoreError("ACCESS_DENIED", "执行需要已发布的 Core 实例")
        if not isinstance(args, dict):
            raise CoreError("INVALID_ARGUMENT", "宿主调用参数必须是对象")
        ref = tool_ref(args.get("ref"))
        route = self._routes.get(ref)
        if route is None:
            raise CoreError("TOOL_UNAVAILABLE", "成员未发布或已撤回")
        item = route.owner
        planned = ref in item.requests or ref in item.approvals
        if action != EXECUTE and not (action == PLAN and planned):
            raise CoreError("ACCESS_DENIED", "当前成员未获此动作许可")
        keys = ("ref", "address", "arguments")
        approval = None
        if action == EXECUTE and planned:
            if ref in item.requests and "direct_plan" in args:
                fields(args, *keys, "direct_plan")
                if not isinstance(args["direct_plan"], str):
                    raise CoreError("INVALID_ARGUMENT", "直接执行计划无效")
                approval = DirectPlan(args["direct_plan"])
            else:
                fields(args, *keys, "approval")
                approval = ApprovedPlan(**fields(args["approval"], "plan_id", "expires_at"))
        else:
            fields(args, *keys)
        if not isinstance(args["arguments"], dict):
            raise CoreError("INVALID_ARGUMENT", "业务参数必须是对象")

        def authorize() -> None:
            if domain != self._domain or self._routes.get(ref) is not route:
                raise CoreError("TOOL_UNAVAILABLE", "执行期间宿主或调用域已失效")

        call = HostCall(
            ref,
            ManagedCallAddress.decode(args["address"]),
            args["arguments"],
            authorize,
            approval,
            caller_domain_id=domain,
        )
        if action == PLAN:
            assert item.plan is not None
            return ProviderResult(item.plan(call), "NO_EFFECT")
        value = await item.host.invoke(call)
        if ref in item.effectful:
            return ProviderResult(value, "EFFECT_OCCURRED")
        authorize()
        return ProviderResult(value, "NO_EFFECT")
