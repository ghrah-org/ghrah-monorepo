"""执行器领域端口：目录/接纳、Kernel 执行运行时、定义文件读取。"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from ghrah_core.entity import (
    ExecutionReply,
    ExecutionRequest,
    ExecutorInstance,
    JsonValue,
    OpenedHandle,
    PlanRequest,
    PublisherPackage,
    ToolReference,
)


class ExecutorPortError(Exception):
    """执行器外部端口不可用；适配器把传输/内核异常翻译为本错误。"""


class ExecutorWaitTimeoutError(ExecutorPortError):
    """等待执行回执超时；Service 据此继续轮询。"""


type ExecuteCallback = Callable[[ExecutionRequest], Awaitable[JsonValue]]
type PlanCallback = Callable[[PlanRequest], Awaitable[JsonValue]]


class ExecutorCatalogPort(Protocol):
    """受信能力目录与执行器接纳状态。"""

    def admitted(self, principal: str) -> ExecutorInstance | None:
        """读取当前获接纳的执行器实例。"""
        ...

    def approval_kind(self, ref: ToolReference) -> str | None:
        """读取成员定义的审批类别。"""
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
