"""Agent 默认工具别名的校验与版本计算。"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict

from ghrah.ability.records import MAX_MODEL_TOOLS, BoundTool, ToolRef, valid_model_tool_name
from ghrah.ability.system_entries import DISCOVERY_ENTRIES
from ghrah.errors import CoreError

_CORE = "ghrah.core"
_AUTOMATIC = {ref.member: ref for ref in DISCOVERY_ENTRIES}
_RESERVED = {
    name: _CORE
    for name in (
        "session_info",
        "run_script",
        "bind_member",
        "unbind_member",
        "end_task",
        "conversation",
    )
} | {"ask": "ghrah.human_input", "send": "ghrah.project_message"}


def name_conflict(name: str, requested: ToolRef, existing: ToolRef) -> CoreError:
    """报告竞争同一个工具名的两份精确成员。"""
    return CoreError(
        "TOOL_NAME_CONFLICT",
        f"工具名 {name} 已绑定 {existing.package}@{existing.version}/{existing.member}，"
        f"无法用于 {requested.package}@{requested.version}/{requested.member}。",
    )


def validate_alias(name: str, ref: ToolRef) -> None:
    """校验模型工具名，并保留内建入口的专用名称。"""
    if not valid_model_tool_name(name):
        raise CoreError(
            "INVALID_TOOL_NAME", "受管工具名仅支持 1 至 64 个字母、数字、下划线或连字符"
        )
    if ref in DISCOVERY_ENTRIES:
        raise CoreError("TOOL_UNAVAILABLE", "系统入口按有效授权自动声明")
    if (automatic := _AUTOMATIC.get(name)) is not None:
        raise CoreError(
            "TOOL_NAME_CONFLICT",
            f"工具名 {name} 由 {automatic.package}@{automatic.version}/{automatic.member} 保留，"
            f"无法用于 {ref.package}@{ref.version}/{ref.member}。",
        )
    if (package := _RESERVED.get(name)) is not None and (ref.package, ref.member) != (
        package,
        name,
    ):
        raise CoreError(
            "TOOL_NAME_CONFLICT",
            f"工具名 {name} 由 {package}@0.1.0/{name} 保留，"
            f"无法用于 {ref.package}@{ref.version}/{ref.member}。",
        )


def indexed_bindings(
    bindings: tuple[tuple[str, ToolRef], ...], *, existing: Mapping[str, ToolRef] | None = None
) -> dict[str, ToolRef]:
    """核对整批绑定并建立按名称索引，重复别名定位到两个成员。"""
    if len(bindings) > MAX_MODEL_TOOLS:
        raise CoreError("INVALID_ARGUMENT", "默认工具绑定数超出上限")
    desired = {}
    for name, ref in bindings:
        if not isinstance(name, str) or existing is None or existing.get(name) != ref:
            validate_alias(name, ref)
        if name in desired:
            raise name_conflict(name, ref, desired[name])
        desired[name] = ref
    return desired


def binding_snapshot(tools: tuple[BoundTool, ...]) -> dict:
    """从持久绑定标识派生快照版本，单项写入与撤权也会改变版本。"""
    bindings = [
        {"binding_id": tool.binding_id, "name": tool.name, "ref": asdict(tool.ref)}
        for tool in tools
    ]
    version = hashlib.sha256(json.dumps(bindings, sort_keys=True).encode()).hexdigest()
    return {"version": version, "bindings": bindings}
