"""兼容原有 Kernel 调用签名，统一由执行器服务处理登记。"""

from dataclasses import asdict

from ghrah.bootstrap.executor import build_executor_service, executor_principal
from ghrah.entity import CallContext, CallerIdentity, LifecycleCommand
from ghrah.entity.executor import registration_command
from ghrah.entity.executor import require_fields as fields
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.registry import AbilityRegistry
from ghrah.service.executor import ACTION, DECLARE, EXECUTE, EXECUTOR_CONTROL, PLAN
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient

__all__ = [
    "ACTION",
    "DECLARE",
    "EXECUTE",
    "EXECUTOR_CONTROL",
    "PLAN",
    "ExecutorRegistry",
    "fields",
    "tool_ref",
]


def tool_ref(value: object) -> ToolRef:
    """把线上引用转换为目录身份，供 Subject 等旧调用方使用。"""
    return ToolRef(**fields(value, "package", "version", "member"))


class ExecutorRegistry:
    """为仍使用字典参数的调用者适配执行器服务。"""

    def __init__(self, caller: KernelClient, registry: AbilityRegistry, publishers: dict) -> None:
        """沿用旧构造签名，装配与生产宿主相同的服务。"""
        self._service = build_executor_service(caller, registry, publishers)

    def lifecycle(self, action: str, args: dict) -> bool:
        """将接纳和撤回参数转换为生命周期命令。"""
        fields(args, "service", "domain_id", "generation")
        return self._service.lifecycle(
            LifecycleCommand(
                action, executor_principal(args["service"]), args["domain_id"], args["generation"]
            )
        )

    def declare(self, context: ProviderContext | CallContext, args: dict) -> dict:
        """从受信上下文投影调用者并转发受托定义。"""
        fields(args, "contract", "definition")
        caller = CallerIdentity(context.principal, context.caller_domain_id)
        return asdict(self._service.declare(caller, args["contract"], args["definition"]))

    async def register(self, context: ProviderContext | CallContext, args: dict) -> dict:
        """保留增量登记、完整发布和查询的原始返回形状。"""
        caller = CallerIdentity(context.principal, context.caller_domain_id)
        return (await self._service.register(caller, registration_command(args))).as_wire()
