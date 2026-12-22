"""把 Kernel 的句柄打开、调用、等待与关闭翻译为执行器运行时端口。"""

from collections.abc import Sequence

from ghrah.entity import (
    ExecutionReply,
    ExecutionRequest,
    JsonValue,
    OpenedHandle,
    PlanRequest,
)
from ghrah.entity.executor import DirectExecutionPlan
from ghrah.ports import (
    ExecutorPortError,
    ExecutorWaitTimeoutError,
)
from ghrah.ports.executor import ExecutorRequestError
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.rpc_requests import RequestError


class KernelExecutorRuntime:
    """执行器运行时端口的 Kernel 适配器。"""

    def __init__(self, caller: KernelClient) -> None:
        """绑定用于打开端口和调用执行器的 Kernel 客户端。"""
        self._caller = caller

    async def open(self, path: str, actions: Sequence[str]) -> OpenedHandle:
        """打开路径并返回实际指向的实例域、契约与句柄。"""
        try:
            receipt = await self._caller.open_receipt(path, actions=list(actions))
        except (RemoteError, OSError) as exc:
            raise ExecutorPortError(str(exc)) from exc
        return OpenedHandle(
            handle_id=receipt["handle_id"],
            domain_id=receipt["domain_id"],
            contract=receipt["contract"],
        )

    async def invoke(self, handle: str, action: str, call: ExecutionRequest | PlanRequest) -> str:
        """按宿主协议序列化引用、地址、参数与可选批准，发起异步调用。"""
        payload: dict[str, JsonValue] = {
            "ref": call.tool.as_wire(),
            "address": call.address.as_wire(),
            "arguments": call.arguments,
        }
        if isinstance(call, ExecutionRequest) and call.approval is not None:
            if isinstance(call.approval, DirectExecutionPlan):
                payload["direct_plan"] = call.approval.plan_id
            else:
                payload["approval"] = call.approval.as_wire()
        try:
            return await self._caller.invoke(handle, action, payload)
        except RequestError as exc:
            raise ExecutorRequestError(exc.code, exc.invocation_id) from exc
        except (RemoteError, OSError) as exc:
            raise ExecutorPortError(str(exc)) from exc

    async def wait(self, invocation: str) -> ExecutionReply:
        """等待调用回执；超时保持可轮询异常，其它传输失败转为端口错误。"""
        try:
            reply = await self._caller.wait(invocation)
        except RemoteError as exc:
            if exc.code == "WAIT_TIMEOUT":
                raise ExecutorWaitTimeoutError(str(exc)) from exc
            raise ExecutorPortError(str(exc)) from exc
        except OSError as exc:
            raise ExecutorPortError(str(exc)) from exc
        return ExecutionReply(
            delivery_status=reply.delivery_status,
            effect_evidence=reply.effect_evidence,
            value=reply.value,
            error_code=reply.error.code if reply.error is not None else None,
            error_message=reply.error.message if reply.error is not None else None,
        )

    async def cancel(self, invocation: str) -> None:
        """请求取消正在进行的调用。"""
        try:
            await self._caller.cancel(invocation)
        except (RemoteError, OSError) as exc:
            raise ExecutorPortError(str(exc)) from exc

    async def close(self, handle: str) -> None:
        """关闭执行器端口或调用句柄。"""
        try:
            await self._caller.close(handle)
        except (RemoteError, OSError) as exc:
            raise ExecutorPortError(str(exc)) from exc
