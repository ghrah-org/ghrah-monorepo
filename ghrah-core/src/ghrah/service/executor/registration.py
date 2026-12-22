"""执行器登记服务：校验主体/契约，编排受管调用并判定效果。"""

import asyncio
from contextlib import suppress

from ghrah.entity import (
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
)
from ghrah.entity.executor import (
    DeclarationResult,
    PublicationQuery,
    PublicationSnapshot,
    PublishExecutorCommand,
    RegistrationResult,
)
from ghrah.legacy.errors import CoreError
from ghrah.ports import (
    DefinitionReaderPort,
    ExecutorCatalogPort,
    ExecutorPortError,
    ExecutorRuntimePort,
    ExecutorWaitTimeoutError,
)
from ghrah.ports.executor import ExecutorRequestError, PublicationPort

ACTION = "register_executor"
EXECUTOR_CONTROL = ("admit_executor", "withdraw_executor")
EXECUTE = "execute"
PLAN = "plan"
DECLARE = "declare_ability"
_ACTION_ADMIT, _ACTION_WITHDRAW = EXECUTOR_CONTROL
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
        self._allowed = {item.principal: item.target for item in publishers}
        if len(self._allowed) != len(publishers):
            raise CoreError("INVALID_ARGUMENT", "执行器发布主体重复")
        self._hosts: dict[str, PublicationPort] = {}
        for principal, target in self._allowed.items():
            if target.delegation is not None:
                catalog.delegate(principal, target.contract, target.delegation)
            for package in target.packages:
                raw = definitions.read_bytes(package.definition)
                catalog.register_definition(principal, target.contract, package, raw)

    def lifecycle(self, command: LifecycleCommand) -> bool:
        """处理接纳或撤回命令；未配置的主体不产生变化。"""
        if command.principal not in self._allowed:
            return False
        instance = ExecutorInstance(command.principal, command.domain_id, command.generation)
        if command.action == _ACTION_ADMIT:
            changed = self._catalog.admit(instance)
        elif command.action == _ACTION_WITHDRAW:
            changed = self._catalog.withdraw(instance)
        else:
            raise CoreError("INVALID_ARGUMENT", "未知执行器生命周期动作")
        if changed:
            self._hosts.pop(command.principal, None)
        return changed

    def _identify(
        self, caller: CallerIdentity, contract: str
    ) -> tuple[ExecutorInstance, PublisherTarget]:
        instance = self._catalog.admitted(caller.principal)
        if instance is None or instance.domain_id != caller.caller_domain_id:
            raise CoreError("ACCESS_DENIED", "执行器调用域未获接纳")
        publisher = self._allowed.get(caller.principal)
        if publisher is None or publisher.contract != contract:
            raise CoreError("ACCESS_DENIED", "执行器契约与核定配置不符")
        return instance, publisher

    def declare(self, caller: CallerIdentity, contract: str, definition: dict) -> DeclarationResult:
        """仅允许已接纳实例按预先委派的范围声明定义。"""
        instance, _ = self._identify(caller, contract)
        return self._catalog.declare(instance, definition)

    async def register(
        self, caller: CallerIdentity, command: RegisterExecutorCommand | PublicationQuery
    ) -> RegistrationResult | PublicationSnapshot:
        """登记增量、发布整组或查询当前实例的完整回执。"""
        instance, publisher = self._identify(caller, command.contract)
        principal = instance.principal
        if isinstance(command, PublicationQuery):
            host = self._hosts.get(principal)
            revision = self._catalog.revision(instance)
            if host is None and revision:
                raise CoreError("STALE_REFERENCE", "增量登记没有完整发布回执")
            return PublicationSnapshot(revision, host.refs if host else ())

        requires_plan = any(self._catalog.requires_plan(ref) for ref in command.refs)
        if command.refs:
            actions = [EXECUTE, PLAN] if requires_plan else [EXECUTE]
            await self._close(await self._open(instance, publisher, actions))

        # 探测期间可能发生撤回或换代。先用原实例查修订，再读本代的发布回执。
        current = self._catalog.revision(instance)
        host = self._hosts.get(principal)
        if isinstance(command, PublishExecutorCommand):
            if (
                host is not None
                and current == command.expected_revision + 1
                and host.refs == command.refs
            ):
                return RegistrationResult(False, current)
        elif host is not None:
            raise CoreError("ACCESS_DENIED", "完整发布后不能增量追加成员")

        async def execute(request: ExecutionRequest) -> JsonValue:
            handle = await self._open(instance, publisher, [EXECUTE])
            try:
                request.authorize()
                return await self._invoke(
                    handle, EXECUTE, request, effectful=self._catalog.effectful(request.tool)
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

        if isinstance(command, PublishExecutorCommand):
            if host is None:
                host = self._catalog.bind(instance, publisher.contract, execute, plan)
            result = host.publish(command.refs, command.expected_revision)
            self._hosts[principal] = host
            return result
        changed = self._catalog.register(
            instance, publisher.contract, command.refs, execute, plan if requires_plan else None
        )
        return RegistrationResult(changed)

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
                try:
                    invocation = invocation or await pending
                except ExecutorRequestError as exc:
                    invocation = exc.invocation_id
                if invocation is not None:
                    await self._runtime.cancel(invocation)
            raise
        except ExecutorRequestError as exc:
            invocation = exc.invocation_id
            if effectful and invocation is not None:
                raise CoreError(
                    "TOOL_EFFECT_UNKNOWN", "无法确认组件执行效果", effect_unknown=True
                ) from exc
            raise CoreError(exc.code, "组件请求交付失败") from exc
        except (ExecutorPortError, TimeoutError) as exc:
            if effectful:
                raise CoreError("TOOL_EFFECT_UNKNOWN", "无法确认组件执行效果") from exc
            raise CoreError("TOOL_UNAVAILABLE", "组件执行端口不可用") from exc
        finally:
            if invocation is not None:
                await self._close(invocation)
        return self._result(reply, action=action, effectful=effectful)

    @staticmethod
    def _result(reply: ExecutionReply, *, action: str, effectful: bool) -> JsonValue:
        """把运行时回执翻译为值或类型化效果错误。"""
        no_effect = reply.effect_evidence in _NO_EFFECT
        delivered = reply.delivery_status == "DELIVERED"
        if (
            action == PLAN
            and delivered
            and reply.error_code is None
            and reply.effect_evidence != "PROVIDER_REPORTED_NO_EFFECT"
        ):
            raise CoreError("TOOL_EFFECT_UNKNOWN", "执行前裁定缺少无效果证据", effect_unknown=True)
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
