"""转发同源 HTTP 构件调用，并保留 Kernel 的失败回执。"""

from aiohttp import web
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient, closing_reference
from ghrah_kernel.rpc_requests import RequestError
from ghrah_kernel.wire import MessageTooLarge

INPUT_ERRORS = {
    "INVALID_ARGUMENT": 400,
    "INVALID_TOOL_NAME": 400,
    "INVALID_TOOL_SELECTION": 400,
    "ACCESS_DENIED": 403,
    "ABILITY_DENIED": 403,
    "WORKSPACE_PATH_PROTECTED": 403,
    "NOT_FOUND": 404,
    "BRANCH_NOT_FOUND": 404,
    "ABILITY_MEMBER_NOT_FOUND": 404,
    "ROUTE_UNAVAILABLE": 404,
    "CONFLICT": 409,
    "TOOL_NAME_CONFLICT": 409,
    "BINDING_VERSION_CONFLICT": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "REVISION_CONFLICT": 409,
    "MCP_CONFIG_CHANGED": 409,
    "RESOURCE_IN_USE": 409,
    "AGENT_CONFIG_CONFLICT": 409,
    "AGENT_EXECUTION_CONFLICT": 409,
    "SESSION_NAME_CONFLICT": 409,
    "BRANCH_NAME_CONFLICT": 409,
    "BRANCH_HEAD_CONFLICT": 409,
    "BRANCH_CONFIGURATION_CONFLICT": 409,
    "BRANCH_CHANGED": 409,
    "BRANCH_ARCHIVED": 409,
    "BRANCH_DEFAULT": 409,
    "BRANCH_FORK_UNAVAILABLE": 409,
    "ACTION_CHAIN_ARCHIVE_UNAVAILABLE": 503,
    "ACTION_CHAIN_CORRUPT": 503,
    "BRANCH_CONFIGURATION_UNAVAILABLE": 409,
    "CONTEXT_BUSY": 409,
    "CONTEXT_CONFLICT": 409,
    "STALE_AGENT_RUN": 409,
    "ROOM_ARCHIVED": 409,
    "MODEL_UNAVAILABLE": 503,
    "AGENT_ARCHIVED": 409,
    "ROOM_READ_ONLY": 409,
    "WAITING_HUMAN_INPUT": 409,
    "PROJECT_ARCHIVED": 409,
    "CREATION_PAUSED": 409,
    "TEMPLATE_ARCHIVED": 409,
    "TOO_LARGE": 413,
    "MESSAGE_TOO_LARGE": 413,
    "REVOKED": 403,
    "EXPIRED": 403,
    "RESULT_EXPIRED": 410,
    "STALE_REFERENCE": 410,
    "MAPPING_QUOTA_EXCEEDED": 429,
    "MAPPING_RESOURCE_EXHAUSTED": 503,
    "MAPPING_DELIVERY_UNKNOWN": 502,
    "PROTOCOL_ERROR": 502,
    "TIMED_OUT": 504,
    "UNSUPPORTED_ARCHIVE": 415,
    "INVALID_PACKAGE": 422,
    "TEMPLATE_CONFIG_UNSUPPORTED": 422,
    "ABILITY_UNAVAILABLE": 422,
    "TOOL_UNAVAILABLE": 422,
    "MCP_UNSUPPORTED_TRANSPORT": 422,
    "MCP_UNSUPPORTED_AUTH": 422,
    "BUSY": 429,
}


class ForwardError(Exception):
    """可以直接投影成同源错误的调用失败。"""

    def __init__(
        self, code: str, effect: str = "PROVIDER_REPORTED_NO_EFFECT", message: str | None = None
    ) -> None:
        super().__init__(code)
        self.code, self.effect, self.message = code, effect, message

    def response(self) -> web.Response:
        """返回调用失败及效果证据。"""
        return error(self.code, INPUT_ERRORS.get(self.code, 503), self.effect, self.message)


def error(
    code: str,
    status: int,
    effect: str = "PROVIDER_REPORTED_NO_EFFECT",
    message: str | None = None,
) -> web.Response:
    """统一 HTTP 错误消息。"""
    payload = {"error": code, "effect": effect}
    if message is not None:
        payload["message"] = message
    return web.json_response(payload, status=status)


async def invoke(
    caller: KernelClient, handle: str, action: str, args: dict, *, timeout_ms: int = 1500
) -> object:
    """传递调用或抛出保留效果证据的异常。"""
    try:
        try:
            invocation = await caller.invoke(handle, action, args, timeout_ms=timeout_ms)
        except RequestError as exc:
            await exc.abandon(caller.rpc)
            raise ForwardError(
                exc.code, "UNKNOWN" if exc.invocation_id else "NOT_DISPATCHED"
            ) from exc
        except MessageTooLarge as exc:
            raise ForwardError("TOO_LARGE", "NOT_DISPATCHED") from exc
        async with closing_reference(caller, invocation):
            wait_ms = min(timeout_ms + 500, 3000)
            while True:
                try:
                    result = await caller.wait(invocation, timeout_ms=wait_ms)
                    break
                except RemoteError as exc:
                    if exc.code != "WAIT_TIMEOUT" or timeout_ms < wait_ms:
                        raise
            if result.error is not None or result.delivery_status != "DELIVERED":
                code = result.error.code if result.error else result.delivery_status
                message = (
                    result.error.message
                    if result.error
                    and (
                        code == "TOOL_NAME_CONFLICT"
                        or (
                            action == "project_agent_create"
                            and code in {"CREATION_PENDING", "TEMPLATE_CONFIG_UNSUPPORTED"}
                        )
                    )
                    else None
                )
                raise ForwardError(code, result.effect_evidence, message)
            return result.value
    except (RemoteError, OSError) as exc:
        raise ForwardError(getattr(exc, "code", "PROVIDER_UNAVAILABLE"), "UNKNOWN") from exc
