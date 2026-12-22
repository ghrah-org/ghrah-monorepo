"""能力包定义、授权说明和一份已绑定的工具。"""

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import (
    identifier,
    text_value,
)

type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
type ToolOutcome = JsonValue | TurnCompletion
type ToolHandler = Callable[[AgentRun, dict[str, JsonValue]], Awaitable[ToolOutcome]]
MAX_TOOL_BYTES = 32_768
MAX_MODEL_TOOLS = 64


def valid_model_tool_name(value: object) -> bool:
    """判断工具名能否用于模型函数声明。"""
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value))


def encode_tool_json(value: JsonValue) -> str:
    """按线上的 JSON 约束校验工具声明、入参或结果。"""
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        )
        if len(encoded.encode("utf-8")) > MAX_TOOL_BYTES:
            raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "工具 JSON 超过大小限制")
    except CoreError:
        raise
    except (TypeError, ValueError, RecursionError) as exc:
        raise CoreError("INVALID_TOOL_JSON", "工具参数或结果必须是有效 JSON") from exc
    return encoded


def runtime_member_name(package: str, member: str) -> str:
    """把目录中按包限定的成员全名还原为运行时局部键。"""
    prefix = f"{package}."
    return member[len(prefix) :] if member.startswith(prefix) else member


def qualified_member_name(package: str, member: str) -> str:
    """生成目录和实例快照使用的按包限定成员全名。"""
    prefix = f"{package}."
    return member if member.startswith(prefix) else prefix + member


def _check_package(package: str, version: str) -> None:
    identifier(package, "能力包标识")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]{1,128}", version):
        raise CoreError("INVALID_ARGUMENT", "能力包版本无效")


@dataclass(frozen=True, slots=True)
class ToolRef:
    """精确到版本与成员的工具标识。"""

    package: str
    version: str
    member: str

    def __post_init__(self) -> None:
        _check_package(self.package, self.version)
        identifier(self.member, "工具成员标识")


@dataclass(frozen=True, slots=True)
class SkillSummary:
    """模型可见的 Skill 目录项，不携带正文。"""

    name: str
    description: str
    path: str


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """一个能力成员在模型工具表里的描述。"""

    member: str
    description: str
    parameters: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        identifier(self.member, "工具成员标识")
        text_value(self.description, "工具描述", max_length=8192, allow_blank=True)
        if not isinstance(self.parameters, dict):
            raise CoreError("INVALID_TOOL_JSON", "工具参数声明必须是 JSON 对象")
        encode_tool_json(self.parameters)


@dataclass(frozen=True, slots=True)
class AbilityPackage:
    """本地宿主注册的版本化能力包及其中的工具成员。"""

    package: str
    version: str
    members: tuple[ToolSpec, ...]

    def __post_init__(self) -> None:
        _check_package(self.package, self.version)
        if not self.members or len({item.member for item in self.members}) != len(self.members):
            raise CoreError("INVALID_ARGUMENT", "能力包工具成员为空或重复")


@dataclass(frozen=True, slots=True)
class GrantDecision:
    """有效权限及其来源，管理员显式决策优先于模板授权。"""

    allowed: bool
    source: Literal["admin", "template"] | None


@dataclass(frozen=True, slots=True)
class BoundTool:
    """一个 Agent 可见的工具绑定，保留防止别名复用的绑定身份。"""

    binding_id: str
    name: str
    ref: ToolRef
    spec: ToolSpec
