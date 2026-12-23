# SPDX-License-Identifier: Apache-2.0
"""边界递归解码。拒绝未知字段、显式空值和隐式数值转换。"""

import re

from ..entity.context import RegistryError
from ..entity.registry_dto import (
    AdmitInputDTO,
    InstanceDTO,
    ReadyInputDTO,
    RegisterInputDTO,
    RouteDTO,
    UploadDTO,
    WithdrawInputDTO,
)


def _invalid() -> RegistryError:
    return RegistryError("INVALID_ARGUMENT", "登记字段、类型或取值无效")


def _fields(value: object, required: set[str], optional: tuple[str, ...] = ()) -> dict:
    if not isinstance(value, dict) or not required <= value.keys() <= required.union(optional):
        raise _invalid()
    if any(item is None for item in value.values()):
        raise _invalid()
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid()
    return value


def _positive(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise _invalid()
    return value


def _generation(data: dict) -> int | None:
    return _positive(data["generation"]) if "generation" in data else None


def _instance(data: dict) -> InstanceDTO:
    return InstanceDTO(*(_text(data[name]) for name in _INSTANCE))


_INSTANCE = ("project_id", "agent_id", "instance_id")


def ready(value: object, _max_body: int = 0) -> ReadyInputDTO:
    """就绪查询只允许空对象。"""
    _fields(value, set())
    return ReadyInputDTO()


def admit(value: object, _max_body: int = 0) -> AdmitInputDTO:
    """管理接纳。兼容 Manager 附带完整实例标识的依赖通知。"""
    required = {"service", "domain_id"}
    if isinstance(value, dict) and value.keys() == required.union(_INSTANCE, {"config_revision"}):
        # Manager 在旧实例没有报告修订时仍会显式传入 null。
        revision = value["config_revision"]
        return AdmitInputDTO(
            _text(value["service"]),
            _text(value["domain_id"]),
            instance=_instance(value),
            config_revision=None if revision is None else _positive(revision),
        )
    data = _fields(value, required, ("generation",))
    return AdmitInputDTO(_text(data["service"]), _text(data["domain_id"]), _generation(data))


def withdraw(value: object, _max_body: int = 0) -> WithdrawInputDTO:
    """接收完整受管三元组或旧式依赖撤回。"""
    if isinstance(value, dict) and value.keys() == {"domain_id", *_INSTANCE}:
        return WithdrawInputDTO(_text(value["domain_id"]), instance=_instance(value))
    data = _fields(value, {"domain_id"}, ("service", "generation"))
    if ("generation" in data) != ("service" in data):
        raise _invalid()
    return WithdrawInputDTO(
        _text(data["domain_id"]),
        _text(data["service"]) if "service" in data else None,
        _generation(data),
    )


def _upload(value: object, action: str) -> UploadDTO:
    data = _fields(value, {"append", "finish", "abort", "max_bytes"}, ("requires_upload_token",))
    names = [_text(data[key]) for key in ("append", "finish", "abort")]
    if (
        len({action, *names}) != 4
        or _positive(data["max_bytes"]) > 256 << 20
        or type(data.get("requires_upload_token", False)) is not bool
    ):
        raise _invalid()
    return UploadDTO(**data)


def route(value: object, max_body: int) -> RouteDTO:
    """解码普通路由或固定阶段预算的上传路由。"""
    data = _fields(
        value, {"method", "path", "action"}, ("timeout_ms", "request_body_bytes", "upload")
    )
    method, path, action = data["method"], _text(data["path"]), _text(data["action"])
    if method not in ("GET", "POST") or not re.fullmatch(r"/api(?:/[a-zA-Z0-9_-]+)+", path):
        raise _invalid()
    if "upload" in data:
        if method != "POST" or {"timeout_ms", "request_body_bytes"}.intersection(data):
            raise _invalid()
        return RouteDTO(method, path, action, upload=_upload(data["upload"], action))
    if "timeout_ms" in data and _positive(data["timeout_ms"]) > 12000:
        raise _invalid()
    body = data.get("request_body_bytes")
    if body is not None and (method != "POST" or (body != "rpc" and _positive(body) > max_body)):
        raise _invalid()
    return RouteDTO(method, path, action, data.get("timeout_ms"), body)


def valid_slot(value: object) -> bool:
    """固定位置与构件声明共用插槽语法。"""
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]*", value) is not None


def register(value: object, max_body: int) -> RegisterInputDTO:
    """完整复制嵌套声明，保留每个可选字段是否出现的信息。"""
    data = _fields(
        value, {"component", "module", "node", "routes"}, ("slots", "target", "generation")
    )
    component, module, node = (_text(data[k]) for k in ("component", "module", "node"))
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-]+\.js", module)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]+", node)
        or not isinstance(data["routes"], list)
        or bool(data["routes"]) != ("target" in data)
    ):
        raise _invalid()
    slots = data.get("slots")
    if slots is not None and (
        not isinstance(slots, list)
        or not all(map(valid_slot, slots))
        or len(set(slots)) != len(slots)
    ):
        raise _invalid()
    return RegisterInputDTO(
        component,
        node,
        module,
        tuple(route(item, max_body) for item in data["routes"]),
        tuple(slots) if slots is not None else None,
        _text(data["target"]) if "target" in data else None,
        _generation(data),
    )
