"""执行器登记兼容门面：保留既有 Kernel 调用入口，业务委托给 ExecutorService。"""

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient

from ghrah_core.bootstrap.executor import build_executor_service
from ghrah_core.entity import (
    CallContext,
    CallerIdentity,
    LifecycleCommand,
    RegisterExecutorCommand,
)
from ghrah_core.legacy.ability.component_tools import ComponentTools
from ghrah_core.legacy.ability.records import ToolRef
from ghrah_core.legacy.errors import CoreError
from ghrah_core.service.executor import EXECUTE, EXECUTOR_CONTROL, PLAN, ExecutorService
from ghrah_core.service.executor.registration import tool_reference

ACTION = "register_executor"

__all__ = [
    "ACTION",
    "EXECUTE",
    "EXECUTOR_CONTROL",
    "ExecutorRegistry",
    "PLAN",
    "fields",
    "tool_ref",
]


def fields(args: object, *keys: str) -> dict:
    """校验 Scheme 操作的参数形状。"""
    if not isinstance(args, dict) or args.keys() != set(keys):
        raise CoreError("INVALID_ARGUMENT", "操作参数缺失或含未知字段")
    return args


def tool_ref(value: object) -> ToolRef:
    """把线上的引用转换为带版本的目录身份，兼容 Workspace 等旧调用方。"""
    return ToolRef(**fields(value, "package", "version", "member"))


class ExecutorRegistry:
    """旧调用路径的薄适配器；实际登记和执行规则都在 ExecutorService。"""

    def __init__(self, caller: KernelClient, registry: ComponentTools, publishers: dict) -> None:
        """按发行版配置构造服务，保持既有构造签名。"""
        self._service: ExecutorService = build_executor_service(caller, registry, publishers)

    def lifecycle(self, action: str, args: dict) -> bool:
        """把 Service Manager 的生命周期动作转为服务命令。"""
        args = fields(args, "service", "domain_id", "generation")
        principal = Subject("ghrah", args["service"], "service").ref
        return self._service.lifecycle(
            LifecycleCommand(action, principal, args["domain_id"], args["generation"])
        )

    async def register(self, context: ProviderContext | CallContext, args: dict) -> bool:
        """把 Kernel 上下文与原始参数转成服务命令并委托登记。"""
        args = fields(args, "contract", "refs")
        if not isinstance(args["refs"], list):
            raise CoreError("INVALID_ARGUMENT", "执行器成员须为完整引用列表")
        command = RegisterExecutorCommand(
            contract=args["contract"],
            refs=tuple(tool_reference(item) for item in args["refs"]),
        )
        return await self._service.register(
            CallerIdentity(context.principal, context.caller_domain_id), command
        )
