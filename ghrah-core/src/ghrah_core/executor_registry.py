"""把 Core 的执行器登记绑定到 Kernel 主体和精确服务实例。"""

import asyncio
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path

from ghrah.ability.component_tools import ComponentAbility, ComponentTools, ExecutorInstance
from ghrah.ability.records import JsonValue, ToolRef
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.errors import CoreError
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient

ACTION = "register_executor"
EXECUTE = "execute"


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


class ExecutorRegistry:
    """装载核定制品并把活动执行器限制为管理器接纳的提供者。"""

    def __init__(self, caller: KernelClient, registry: ComponentTools, publishers: dict) -> None:
        self._caller = caller
        self._registry = registry
        self._allowed: dict[str, _Publisher] = {}
        self._admitted: dict[str, ExecutorInstance] = {}
        for service, item in publishers.items():
            item = fields(item, "path", "contract", "packages")
            principal = Subject("ghrah", service, "service").ref
            path, contract = item["path"], item["contract"]
            if not isinstance(path, str) or not path.startswith("/"):
                raise CoreError("INVALID_ARGUMENT", "执行器目标须为绝对命名路径")
            if not isinstance(item["packages"], list) or not item["packages"]:
                raise CoreError("INVALID_ARGUMENT", "执行器须交付至少一个核定的能力包")
            self._allowed[principal] = _Publisher(path, contract)
            for package in item["packages"]:
                pkg = fields(package, "package", "version", "digest", "definition", "readonly")
                source = ComponentAbility(
                    pkg["package"],
                    pkg["version"],
                    pkg["digest"],
                    principal,
                    contract,
                    tuple(pkg["readonly"]),
                )
                self._registry.register_definition(source, Path(pkg["definition"]).read_bytes())

    def lifecycle(self, action: str, args: dict) -> bool:
        """消费 Service Manager 的接纳和撤回回执。"""
        args = fields(args, "service", "domain_id", "generation")
        principal = Subject("ghrah", args["service"], "service").ref
        if principal not in self._allowed:
            return False
        instance = ExecutorInstance(principal, args["domain_id"], args["generation"])
        if action == "admit_executor":
            changed = self._registry.admit(instance)
            self._admitted[principal] = instance
        else:
            changed = self._registry.withdraw(instance)
            if changed:
                self._admitted.pop(principal, None)
        return changed

    async def register(self, context: ProviderContext, args: dict) -> bool:
        """从 Kernel 上下文识别登记者，并验证目标句柄来自同一实例和契约。"""
        args = fields(args, "contract", "refs")
        instance = self._admitted.get(context.principal)
        if instance is None or instance.domain_id != context.caller_domain_id:
            raise CoreError("ACCESS_DENIED", "执行器调用域未获接纳")
        publisher = self._allowed[context.principal]
        if publisher.contract != args["contract"]:
            raise CoreError("ACCESS_DENIED", "执行器契约与核定配置不符")
        if not isinstance(args["refs"], list):
            raise CoreError("INVALID_ARGUMENT", "执行器成员须为完整引用列表")
        refs = tuple(tool_ref(item) for item in args["refs"])
        await self._close(await self._open(instance, publisher))

        async def execute(
            ref: ToolRef, address: ManagedCallAddress, arguments: dict[str, JsonValue]
        ) -> JsonValue:
            handle = await self._open(instance, publisher)
            try:
                return await self._caller.call(
                    handle,
                    EXECUTE,
                    {"ref": asdict(ref), "address": address.wire(), "arguments": arguments},
                )
            except RemoteError as exc:
                if exc.code in {
                    "STALE_REFERENCE",
                    "INVALID_HANDLE",
                    "PROVIDER_UNAVAILABLE",
                    "REVOKED",
                }:
                    raise CoreError("TOOL_UNAVAILABLE", "执行器实例不可用") from exc
                raise CoreError(exc.code, str(exc)) from exc
            finally:
                await self._close(handle)

        return self._registry.register(instance, publisher.contract, refs, execute)

    async def _open(self, instance: ExecutorInstance, publisher: _Publisher) -> str:
        opening = asyncio.create_task(self._caller.open_receipt(publisher.path, actions=[EXECUTE]))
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
