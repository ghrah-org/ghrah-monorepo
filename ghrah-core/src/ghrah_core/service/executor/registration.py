"""执行器登记服务：校验主体/契约，编排受管调用并判定效果。"""

import asyncio
from contextlib import suppress

from ghrah_core.entity import (
    CallerIdentity,
    ExecutionReply,
    ExecutionRequest,
    ExecutorInstance,
    JsonValue,
    LifecycleCommand,
    PlanRequest,
    PublisherRegistration,
    PublisherTarget,
    RegisterExecutorCommand,
    ToolReference,
)
from ghrah_core.legacy.errors import CoreError
from ghrah_core.ports import (
    DefinitionReaderPort,
    ExecutorCatalogPort,
    ExecutorPortError,
    ExecutorRuntimePort,
    ExecutorWaitTimeoutError,
)

ACTION = "register_executor"
EXECUTOR_CONTROL = ("admit_executor", "withdraw_executor")
EXECUTE = "execute"
PLAN = "plan"
_ACTION_PLAN = "plan"
_ACTION_ADMIT = "admit_executor"
_UNAVAILABLE = {"STALE_REFERENCE", "INVALID_HANDLE", "PROVIDER_UNAVAILABLE", "REVOKED"}
_NO_EFFECT = {"NOT_DISPATCHED", "PROVIDER_REPORTED_NO_EFFECT"}


class ExecutorService:
    """按发行配置登记受信执行器，并把执行调用限制在已接纳实例内。"""

    def __init__(
        self,
        *,
        catalog: ExecutorCatalogPort,
        runtime: ExecutorRuntimePort,
        definitions: DefinitionReaderPort,
        publishers: tuple[PublisherRegistration, ...],
    ) -> None:
        """登记核定能力定义；发行配置由装配层解析为实体后传入。"""
        self._catalog = catalog
        self._runtime = runtime
        self._allowed: dict[str, PublisherTarget] = {}
        for registration in publishers:
            target = registration.target
            self._allowed[registration.principal] = target
            for package in target.packages:
                raw = definitions.read_bytes(package.definition)
                catalog.register_definition(registration.principal, target.contract, package, raw)

    def lifecycle(self, command: LifecycleCommand) -> bool:
        """处理接纳或撤回命令；未配置的主体不产生变化。"""
        if command.principal not in self._allowed:
            return False
        instance = ExecutorInstance(command.principal, command.domain_id, command.generation)
        if command.action == _ACTION_ADMIT:
            return self._catalog.admit(instance)
        return self._catalog.withdraw(instance)

    async def register(self, caller: CallerIdentity, command: RegisterExecutorCommand) -> bool:
        """校验调用域、主体契约与审批需求，向目录登记可执行回调。"""
        instance = self._catalog.admitted(caller.principal)
        if instance is None or instance.domain_id != caller.caller_domain_id:
            raise CoreError("ACCESS_DENIED", "执行器调用域未获接纳")
        publisher = self._allowed.get(caller.principal)
        if publisher is None or publisher.contract != command.contract:
            raise CoreError("ACCESS_DENIED", "执行器契约与核定配置不符")
        requires_plan = any(self._catalog.approval_kind(ref) is not None for ref in command.refs)
        actions = [EXECUTE, PLAN] if requires_plan else [EXECUTE]
        await self._close(await self._open(instance, publisher, actions))

        async def execute(request: ExecutionRequest) -> JsonValue:
            handle = await self._open(instance, publisher, [EXECUTE])
            try:
                request.authorize()
                return await self._invoke(
                    handle, EXECUTE, request, effectful=request.approval is not None
                )
            finally:
                await self._close(handle)

        async def plan(request: PlanRequest) -> JsonValue:
            async with asyncio.timeout(5):
                handle = await self._open(instance, publisher, [PLAN])
                try:
                    return await self._invoke(handle, PLAN, request)
                finally:
                    await self._close(handle)

        return self._catalog.register(
            instance, publisher.contract, command.refs, execute, plan if requires_plan else None
        )

    async def _invoke(
        self,
        handle: str,
        action: str,
        call: ExecutionRequest | PlanRequest,
        *,
        effectful: bool = False,
    ) -> JsonValue:
        pending = asyncio.create_task(self._runtime.invoke(handle, action, call))
        invocation: str | None = None
        try:
            invocation = await asyncio.shield(pending)
            while True:
                try:
                    reply = await self._runtime.wait(invocation)
                    break
                except ExecutorWaitTimeoutError:
                    continue
        except asyncio.CancelledError:
            with suppress(ExecutorPortError, TimeoutError):
                invocation = invocation or await pending
                if invocation is not None:
                    await self._runtime.cancel(invocation)
            raise
        except (ExecutorPortError, TimeoutError) as exc:
            if effectful:
                raise CoreError("TOOL_EFFECT_UNKNOWN", "无法确认组件执行效果") from exc
            raise CoreError("TOOL_UNAVAILABLE", "组件执行端口不可用") from exc
        finally:
            if invocation is not None:
                await self._close(invocation)
        return self._result(reply, effectful=effectful)

    @staticmethod
    def _result(reply: ExecutionReply, *, effectful: bool) -> JsonValue:
        """把运行时回执翻译为值或类型化效果错误。"""
        no_effect = reply.effect_evidence in _NO_EFFECT
        delivered = reply.delivery_status == "DELIVERED"
        if effectful and (
            ((reply.error_code is not None or not delivered) and not no_effect)
            or (
                reply.error_code is None
                and delivered
                and reply.effect_evidence != "PROVIDER_REPORTED_EFFECT"
            )
        ):
            raise CoreError("TOOL_EFFECT_UNKNOWN", "组件执行回执缺少明确的效果证据")
        if reply.error_code is not None:
            code = "TOOL_UNAVAILABLE" if reply.error_code in _UNAVAILABLE else reply.error_code
            raise CoreError(code, reply.error_message or "")
        if not delivered:
            raise CoreError("TOOL_UNAVAILABLE", "组件执行结果未能交付")
        return reply.value

    async def _open(
        self, instance: ExecutorInstance, publisher: PublisherTarget, actions: list[str]
    ) -> str:
        opening = asyncio.create_task(self._runtime.open(publisher.path, actions))
        try:
            opened = await asyncio.shield(opening)
        except asyncio.CancelledError:
            with suppress(ExecutorPortError):
                await self._close((await opening).handle_id)
            raise
        except ExecutorPortError as exc:
            raise CoreError("TOOL_UNAVAILABLE", "无法打开核定的执行器端口") from exc
        if (opened.domain_id, opened.contract) != (instance.domain_id, publisher.contract):
            await self._close(opened.handle_id)
            raise CoreError("TOOL_UNAVAILABLE", "执行器端口所指实例或契约已变更")
        return opened.handle_id

    async def _close(self, handle: str) -> None:
        with suppress(ExecutorPortError):
            await self._runtime.close(handle)


def tool_reference(value: object) -> ToolReference:
    """校验线上引用形状并转为精确版本引用实体。"""
    if not isinstance(value, dict) or value.keys() != {"package", "version", "member"}:
        raise CoreError("INVALID_ARGUMENT", "操作参数缺失或含未知字段")
    return ToolReference(package=value["package"], version=value["version"], member=value["member"])
