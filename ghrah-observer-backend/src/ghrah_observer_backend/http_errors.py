# SPDX-License-Identifier: Apache-2.0
"""同源接口的兼容状态表和失败正文。"""

from aiohttp import web

from .entity.gateway import ForwardError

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
    "TEMPLATE_ARCHIVED": 409,
    "CREATION_PAUSED": 409,
    "TEMPLATE_CONFIG_UNSUPPORTED": 422,
    "TEMPLATE_VERSION_CONFLICT": 409,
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
    "ABILITY_UNAVAILABLE": 422,
    "TOOL_UNAVAILABLE": 422,
    "MCP_UNSUPPORTED_TRANSPORT": 422,
    "MCP_UNSUPPORTED_AUTH": 422,
    "BUSY": 429,
}


def error(code: str, status: int) -> web.Response:
    """在任何调用开始前拒绝 HTTP 请求。"""
    return web.json_response({"error": code, "effect": "NOT_DISPATCHED"}, status=status)


def failure(exc: ForwardError) -> web.Response:
    """保留提供方的稳定错误码，只有允许展示的消息可以越过网关。"""
    payload = {"error": exc.code, "effect": exc.effect}
    if (
        exc.code in {"TOOL_NAME_CONFLICT", "CREATION_PENDING", "TEMPLATE_CONFIG_UNSUPPORTED"}
        and exc.message is not None
    ):
        payload["message"] = exc.message
    if exc.stage is not None:
        payload["stage"] = exc.stage
    return web.json_response(payload, status=INPUT_ERRORS.get(exc.code, 503))
