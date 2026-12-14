"""把 Core 的执行器登记绑定到 Kernel 主体和精确服务实例。"""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path

from ghrah.ability.delegation import DefinitionDelegation
from ghrah.ability.host import ComponentExecute, ComponentPlan, HostCall, HostOffer
from ghrah.ability.records import JsonValue, ToolRef
from ghrah.ability.registry import AbilityRegistry, ComponentAbility, ExecutorInstance
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.tool_approval import DirectPlan, ExecutionPlan
from ghrah.errors import CoreError
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.rpc_requests import RequestError

ACTION = "register_executor"
DECLARE = "declare_ability"
EXECUTOR_CONTROL = ("admit_executor", "withdraw_executor")
EXECUTE = "execute"
PLAN = "plan"
_UNAVAILABLE = {"STALE_REFERENCE", "INVALID_HANDLE", "PROVIDER_UNAVAILABLE", "REVOKED"}


def fields(args: object, *keys: str) -> dict:
    """校验 Scheme 操作的参数形状。"""
    if not isinstance(args, dict) or args.keys() != set(keys):
        raise CoreError("INVALID_ARGUMENT", "操作参数缺失或含未知字段")
    return args


def tool_ref(value: object) -> ToolRef:
    """把线上的引用转换为带版本的目录身份。"""
    return ToolRef(**fields(value, "package", "version", "member"))


@dataclass(frozen=True, slots=True)
class _Publisher:
    path: str
    contract: str


@dataclass(slots=True)
class _KernelHost:
    """同一受信域的远端代理，更新供给时保留未变成员的在途调用。"""

    instance: ExecutorInstance
    offer: HostOffer
    execute: ComponentExecute
    plan: ComponentPlan

    def describe(self) -> HostOffer:
        """读取当前登记的完整成员集合。"""
        return self.offer

    async def invoke(self, call: HostCall) -> JsonValue:
        """由 Kernel 重新打开精确实例的执行端口。"""
        return await self.execute(
            call.ref, call.address, call.arguments, call.approval, call.authorize
        )


class ExecutorRegistry:
    """装载核定制品并把活动执行器限制为管理器接纳的提供者。"""

    def __init__(self, caller: KernelClient, registry: AbilityRegistry, publishers: dict) -> None:
        self._caller = caller
        self._registry = registry
        self._hosts: dict[str, _KernelHost] = {}
        self._allowed: dict[str, _Publisher] = {}
        for service, item in publishers.items():
            delegated = isinstance(item, dict) and "delegation" in item
            item = fields(item, "path", "contract", "delegation" if delegated else "packages")
            principal = Subject("ghrah", service, "service").ref
            path, contract = item["path"], item["contract"]
            if not isinstance(path, str) or not path.startswith("/"):
                raise CoreError("INVALID_ARGUMENT", "执行器目标须为绝对命名路径")
            self._allowed[principal] = _Publisher(path, contract)
            if delegated:
                scope = DefinitionDelegation.from_config(contract, item["delegation"])
                self._registry.delegate(principal, scope)
                continue
            if not isinstance(item["packages"], list) or not item["packages"]:
                raise CoreError("INVALID_ARGUMENT", "执行器须交付至少一个核定的能力包")
            for package in item["packages"]:
                if not isinstance(package, dict):
                    raise CoreError("INVALID_ARGUMENT", "执行器定义必须使用配置表")
                pkg = package.copy()
                completion = pkg.pop("turn_completion", [])
                if not isinstance(completion, list) or not all(
                    isinstance(x, str) for x in completion
                ):
                    raise CoreError("INVALID_ARGUMENT", "轮次完成成员必须使用名称列表")
                approvals = pkg.pop("approvals", {})
                requests = pkg.pop("requests", {})
                if not isinstance(requests, dict):
                    raise CoreError("INVALID_ARGUMENT", "申请成员必须使用配置表")
                if not isinstance(approvals, dict):
                    raise CoreError("INVALID_ARGUMENT", "审批成员必须使用配置表")
                fields(pkg, "package", "version", "digest", "definition", "readonly")
                source = ComponentAbility(
                    pkg["package"],
                    pkg["version"],
                    pkg["digest"],
                    principal,
                    contract,
                    tuple(pkg["readonly"]),
                    tuple(approvals.items()),
                    turn_completion=tuple(completion),
                    requests=tuple(requests.items()),
                )
                definition = Path(pkg["definition"])
                self._registry.register_definition(
                    source, definition.read_bytes(), definition_path=definition
                )

    def lifecycle(self, action: str, args: dict) -> bool:
        """消费 Service Manager 的接纳和撤回回执。"""
        args = fields(args, "service", "domain_id", "generation")
        principal = Subject("ghrah", args["service"], "service").ref
        if principal not in self._allowed:
            return False
        instance = ExecutorInstance(principal, args["domain_id"], args["generation"])
        if action == "admit_executor":
            changed = self._registry.admit(instance)
        else:
            changed = self._registry.withdraw(instance)
        if changed:
            self._hosts.pop(principal, None)
        return changed

    def _identify(
        self, context: ProviderContext, contract: str
    ) -> tuple[ExecutorInstance, _Publisher]:
        instance = self._registry.admitted(context.principal)
        if instance is None or instance.domain_id != context.caller_domain_id:
            raise CoreError("ACCESS_DENIED", "执行器调用域未获接纳")
        publisher = self._allowed[context.principal]
        if publisher.contract != contract:
            raise CoreError("ACCESS_DENIED", "执行器契约与核定配置不符")
        return instance, publisher

    def declare(self, context: ProviderContext, args: dict) -> dict:
        """受托服务只能提交定义数据，不接受调用方指定的文件路径或发布身份。"""
        fields(args, "contract", "definition")
        instance, _ = self._identify(context, args["contract"])
        return self._registry.declare_delegated(instance, args["definition"])

    async def register(self, context: ProviderContext, args: dict) -> dict:
        """从 Kernel 上下文识别登记者，并验证目标句柄来自同一实例和契约。"""
        replace = isinstance(args, dict) and "expected_revision" in args
        query = isinstance(args, dict) and args.get("query") == "publication"
        if query:
            fields(args, "contract", "query")
        elif replace:
            fields(args, "contract", "refs", "expected_revision")
        else:
            fields(args, "contract", "refs")
        instance, publisher = self._identify(context, args["contract"])
        if query:
            host = self._hosts.get(context.principal)
            revision = self._registry.revision(instance)
            if host is None and revision:
                raise CoreError("STALE_REFERENCE", "增量登记没有完整发布回执")
            refs = host.offer.refs if host is not None else ()
            return {"revision": revision, "refs": [asdict(ref) for ref in refs]}
        if not isinstance(args["refs"], list):
            raise CoreError("INVALID_ARGUMENT", "执行器成员须为完整引用列表")
        refs = tuple(tool_ref(item) for item in args["refs"])
        requires_plan = any(self._registry.requires_plan(ref) for ref in refs)
        actions = [EXECUTE, PLAN] if requires_plan else [EXECUTE]
        if refs:
            await self._close(await self._open(instance, publisher, actions))

        async def execute(
            ref: ToolRef,
            address: ManagedCallAddress,
            arguments: dict[str, JsonValue],
            approval: ExecutionPlan | None,
            authorize: Callable[[], None],
        ) -> JsonValue:
            payload = {"ref": asdict(ref), "address": address.wire(), "arguments": arguments}
            if isinstance(approval, DirectPlan):
                payload["direct_plan"] = approval.plan_id
            elif approval is not None:
                payload["approval"] = asdict(approval)
            handle = await self._open(instance, publisher, [EXECUTE])
            try:
                authorize()
                return await self._invoke(
                    handle, EXECUTE, payload, effectful=self._registry.effectful(ref)
                )
            finally:
                await self._close(handle)

        async def plan(ref: ToolRef, address: ManagedCallAddress, arguments: dict) -> dict:
            async with asyncio.timeout(5):
                handle = await self._open(instance, publisher, [PLAN])
                try:
                    return await self._invoke(
                        handle,
                        PLAN,
                        {
                            "ref": asdict(ref),
                            "address": address.wire(),
                            "arguments": arguments,
                        },
                    )
                finally:
                    await self._close(handle)

        principal = instance.principal
        host = self._hosts.get(principal)
        current = self._registry.revision(instance)
        if not replace:
            if host is not None:
                raise CoreError("ACCESS_DENIED", "完整发布后不能增量追加成员")
            changed = self._registry.register(
                instance, publisher.contract, refs, execute, plan if requires_plan else None
            )
            return {"changed": changed}

        offer = HostOffer(publisher.contract, refs)
        expected = args["expected_revision"]
        if host is None:
            host = _KernelHost(instance, offer, execute, plan)
        elif (
            type(expected) is int
            and expected >= 0
            and current == expected + 1
            and offer == host.offer
        ):
            # 原样补领最近一次完整发布的回执。旧集合绝不能覆盖后续发布。
            return {"changed": False, "revision": current}
        previous = host.offer
        host.offer = offer
        try:
            result = self._registry.publish(
                instance, host, plan=host.plan, expected_revision=expected
            )
        except CoreError:
            host.offer = previous
            raise
        self._hosts[principal] = host
        return asdict(result)

    async def _invoke(
        self, handle: str, action: str, payload: dict, *, effectful: bool = False
    ) -> JsonValue:
        pending = asyncio.create_task(self._caller.invoke(handle, action, payload))
        invocation = None
        try:
            invocation = await asyncio.shield(pending)
            while True:
                try:
                    reply = await self._caller.wait(invocation)
                    break
                except RemoteError as exc:
                    if exc.code != "WAIT_TIMEOUT":
                        raise
        except asyncio.CancelledError:
            with suppress(RemoteError, OSError, TimeoutError):
                try:
                    invocation = invocation or await pending
                except RequestError as exc:
                    invocation = exc.invocation_id
                if invocation is not None:
                    await self._caller.cancel(invocation)
            raise
        except RequestError as exc:
            invocation = exc.invocation_id
            if effectful and invocation is not None:
                raise CoreError(
                    "TOOL_EFFECT_UNKNOWN", "无法确认组件执行效果", effect_unknown=True
                ) from exc
            raise CoreError(exc.code, "组件请求交付失败") from exc
        except (RemoteError, OSError, TimeoutError) as exc:
            if effectful:
                raise CoreError("TOOL_EFFECT_UNKNOWN", "无法确认组件执行效果") from exc
            raise CoreError("TOOL_UNAVAILABLE", "组件执行端口不可用") from exc
        finally:
            if invocation is not None:
                await self._close(invocation)
        no_effect = reply.effect_evidence in {"NOT_DISPATCHED", "PROVIDER_REPORTED_NO_EFFECT"}
        delivered = reply.delivery_status == "DELIVERED"
        if (
            action == PLAN
            and delivered
            and reply.error is None
            and reply.effect_evidence != "PROVIDER_REPORTED_NO_EFFECT"
        ):
            raise CoreError("TOOL_EFFECT_UNKNOWN", "执行前裁定缺少无效果证据", effect_unknown=True)
        if effectful and (
            ((reply.error is not None or not delivered) and not no_effect)
            or (
                reply.error is None
                and delivered
                and reply.effect_evidence != "PROVIDER_REPORTED_EFFECT"
            )
        ):
            raise CoreError("TOOL_EFFECT_UNKNOWN", "组件执行回执缺少明确的效果证据")
        if reply.error is not None:
            code = "TOOL_UNAVAILABLE" if reply.error.code in _UNAVAILABLE else reply.error.code
            raise CoreError(code, reply.error.message)
        if not delivered:
            raise CoreError("TOOL_UNAVAILABLE", "组件执行结果未能交付")
        return reply.value

    async def _open(
        self, instance: ExecutorInstance, publisher: _Publisher, actions: list[str]
    ) -> str:
        opening = asyncio.create_task(self._caller.open_receipt(publisher.path, actions=actions))
        try:
            receipt = await asyncio.shield(opening)
        except asyncio.CancelledError:
            with suppress(RemoteError, OSError):
                await self._close((await opening)["handle_id"])
            raise
        except (RemoteError, OSError) as exc:
            raise CoreError("TOOL_UNAVAILABLE", "无法打开核定的执行器端口") from exc
        if (receipt["domain_id"], receipt["contract"]) != (instance.domain_id, publisher.contract):
            await self._close(receipt["handle_id"])
            raise CoreError("TOOL_UNAVAILABLE", "执行器端口所指实例或契约已变更")
        return receipt["handle_id"]

    async def _close(self, handle: str) -> None:
        with suppress(RemoteError, OSError):
            await self._caller.close(handle)
