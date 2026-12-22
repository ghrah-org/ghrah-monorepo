"""执行器领域端口：目录/接纳、Kernel 执行运行时、定义文件读取。"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from ghrah.entity import (
    ExecutionReply,
    ExecutionRequest,
    ExecutorInstance,
    JsonValue,
    OpenedHandle,
    PlanRequest,
    PublisherPackage,
    ToolReference,
)
from ghrah.entity.executor import DeclarationResult, DelegationScope, RegistrationResult


class ExecutorPortError(Exception):
    """执行器外部端口不可用；适配器把传输/内核异常翻译为本错误。"""


class ExecutorRequestError(ExecutorPortError):
    """请求交付失败，可能已有须回收的调用句柄。"""

    def __init__(self, code: str, invocation_id: str | None) -> None:
        super().__init__(code)
        self.code = code
        self.invocation_id = invocation_id


class ExecutorWaitTimeoutError(ExecutorPortError):
    """等待执行回执超时；Service 据此继续轮询。"""


type ExecuteCallback = Callable[[ExecutionRequest], Awaitable[JsonValue]]
type PlanCallback = Callable[[PlanRequest], Awaitable[JsonValue]]


class PublicationPort(Protocol):
    """同一实例的稳定宿主，原子替换成员时复用未变的路由。"""

    @property
    def refs(self) -> tuple[ToolReference, ...]:
        """读取最近成功提交的完整成员集合。"""
        ...

    def publish(
        self, refs: tuple[ToolReference, ...], expected_revision: int
    ) -> RegistrationResult:
        """对照目录修订提交，失败保留先前供给。"""
        ...


class ExecutorCatalogPort(Protocol):
    """受信能力目录与执行器接纳状态。"""

    def admitted(self, principal: str) -> ExecutorInstance | None:
        """读取当前获接纳的执行器实例。"""
        ...

    def delegate(self, principal: str, contract: str, scope: DelegationScope) -> None:
        """登记发行方核准的命名范围。"""
        ...

    def declare(self, instance: ExecutorInstance, definition: dict) -> DeclarationResult:
        """由当前受托实例提交定义数据。"""
        ...

    def revision(self, instance: ExecutorInstance) -> int:
        """读取指定实例当前的目录修订。"""
        ...

    def bind(
        self,
        instance: ExecutorInstance,
        contract: str,
        execute: ExecuteCallback,
        plan: PlanCallback,
    ) -> PublicationPort:
        """为整组发布建立稳定的宿主适配器。"""
        ...

    def requires_plan(self, ref: ToolReference) -> bool:
        """审批和主动申请都需要先规划。"""
        ...

    def effectful(self, ref: ToolReference) -> bool:
        """读取受信目录对该成员的效果判断。"""
        ...

    def register_definition(
        self, principal: str, contract: str, package: PublisherPackage, raw: bytes
    ) -> None:
        """登记核定的能力定义原文。"""
        ...

    def register(
        self,
        instance: ExecutorInstance,
        contract: str,
        refs: tuple[ToolReference, ...],
        execute: ExecuteCallback,
        plan: PlanCallback | None,
    ) -> bool:
        """登记已接纳实例的成员与执行回调。"""
        ...

    def admit(self, instance: ExecutorInstance) -> bool:
        """接纳执行器实例。"""
        ...

    def withdraw(self, instance: ExecutorInstance) -> bool:
        """撤回执行器实例。"""
        ...


class ExecutorRuntimePort(Protocol):
    """向执行器端口打开、调用并等待结果的运行时能力。"""

    async def open(self, path: str, actions: Sequence[str]) -> OpenedHandle:
        """打开指定路径并返回实际指向的域与契约。"""
        ...

    async def invoke(self, handle: str, action: str, call: ExecutionRequest | PlanRequest) -> str:
        """发起一次异步执行并返回调用句柄。"""
        ...

    async def wait(self, invocation: str) -> ExecutionReply:
        """等待调用回执；持续超时抛出 ExecutorWaitTimeoutError。"""
        ...

    async def cancel(self, invocation: str) -> None:
        """请求取消正在进行的调用。"""
        ...

    async def close(self, handle: str) -> None:
        """关闭端口或调用句柄。"""
        ...


class DefinitionReaderPort(Protocol):
    """读取发行版核定的能力定义文件。"""

    def read_bytes(self, path: str) -> bytes:
        """读取定义原文；文件系统错误直接向上抛出。"""
        ...
