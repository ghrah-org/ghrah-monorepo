"""受管模型动作的对象校验与只读调用视图。"""

from __future__ import annotations

from typing import Any

from .gateway import GatewayRequestError
from .models import ModelInvocation, ModelRequest

_SUBMIT_KEYS = {"client_request_key", "purpose", "messages", "response_format", "limits"}
_LIMIT_KEYS = {"timeout_seconds", "max_output_tokens"}
_FORMAT_KEYS = {"kind", "name", "schema"}


def _invalid(message: str) -> GatewayRequestError:
    return GatewayRequestError("INVALID_REQUEST", message)


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{label}必须为非空字符串")
    return value


def parse_submit(arguments: dict[str, Any]) -> tuple[str, ModelRequest]:
    """把公开 wire 请求转换为内部规范对象；不接纳未声明字段。"""
    if set(arguments) != _SUBMIT_KEYS:
        raise _invalid("submit 参数必须且只能包含提交键、用途、消息、格式与限制")
    key = _text(arguments["client_request_key"], "提交键")
    purpose = _text(arguments["purpose"], "用途")
    messages = arguments["messages"]
    if not isinstance(messages, list) or len(messages) != 2:
        raise _invalid("messages 必须是 system 与 user 两条消息")
    roles = ("system", "user")
    contents: list[str] = []
    for message, role in zip(messages, roles, strict=True):
        if not isinstance(message, dict) or set(message) != {"role", "content"}:
            raise _invalid("消息必须是只含 role 与 content 的对象")
        if message["role"] != role:
            raise _invalid("messages 必须先 system 后 user")
        contents.append(_text(message["content"], "消息内容"))
    wire_format = arguments["response_format"]
    if not isinstance(wire_format, dict) or set(wire_format) != _FORMAT_KEYS:
        raise _invalid("response_format 必须声明 kind、name 与 schema")
    if wire_format["kind"] != "json_schema":
        raise _invalid("仅支持 json_schema 响应格式")
    _text(wire_format["name"], "响应格式名称")
    schema = wire_format["schema"]
    if not isinstance(schema, dict):
        raise _invalid("response_format.schema 必须为对象")
    limits = arguments["limits"]
    if not isinstance(limits, dict) or set(limits) != _LIMIT_KEYS:
        raise _invalid("limits 必须且只能包含 timeout_seconds 与 max_output_tokens")
    timeout = limits["timeout_seconds"]
    output_tokens = limits["max_output_tokens"]
    if (
        not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or not isinstance(output_tokens, int)
        or isinstance(output_tokens, bool)
    ):
        raise _invalid("模型限制必须为整数")
    try:
        request = ModelRequest(
            purpose=purpose,
            system_prompt=contents[0],
            user_content=contents[1],
            response_schema=schema,
            max_output_tokens=output_tokens,
            timeout_seconds=timeout,
        )
    except ValueError as exc:
        raise _invalid(str(exc)) from exc
    return key, request


def invocation_view(invocation: ModelInvocation) -> dict[str, Any]:
    """序列化稳定调用视图；失败不携带迟到输出，成功不携带错误。"""
    value: dict[str, Any] = {
        "invocation_id": invocation.invocation_id,
        "status": invocation.status,
    }
    if invocation.status == "succeeded":
        value["output_text"] = invocation.output_text
        if invocation.model is not None:
            value["model"] = invocation.model
        if invocation.usage:
            value["usage"] = dict(invocation.usage)
    elif invocation.status == "failed":
        value["error"] = {
            "code": invocation.error_code or "MODEL_FAILED",
            "message": invocation.error_message or "模型调用未成功完成",
            "retryable": invocation.retryable,
        }
    return value
