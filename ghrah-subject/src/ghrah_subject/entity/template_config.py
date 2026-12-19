"""模板配置的不可变值对象与写入参数。"""

from dataclasses import dataclass
from typing import Literal

from .common import CommandResult

TEMPLATE_FORMAT = "ghrah.agent-templates.v1"
ENDPOINT_NAME_LIMIT = 256


def is_endpoint_name(name: str) -> bool:
    """保留合法端点名的原始空格。"""
    return (
        bool(name.strip())
        and len(name) <= ENDPOINT_NAME_LIMIT
        and not any(c in name for c in "\r\n\0")
    )


def ability_package(namespace: str, name: str) -> str:
    """相同命名空间和名称用单段包名表示。"""
    return namespace if namespace == name else f"{namespace}.{name}"


@dataclass(frozen=True, slots=True)
class SummaryMetadata:
    namespace: str
    name: str
    title: str = ""
    tags: tuple[str, ...] = ()
    deprecated: bool = False


@dataclass(frozen=True, slots=True)
class Metadata(SummaryMetadata):
    description: str = ""
    icon: str = ""


@dataclass(frozen=True, slots=True)
class JsonObject:
    """只用于旧版模型与窗口扩展，以校验后的 JSON 文本保留任意层级的值。"""

    encoded: str


@dataclass(frozen=True, slots=True)
class Model:
    endpoint_name: str | None = None
    model_overrides: JsonObject | None = None


@dataclass(frozen=True, slots=True)
class Prompt:
    system_prompt: str = ""


@dataclass(frozen=True, slots=True)
class Persistence:
    type: str | None = None
    compress: bool | None = None
    auto_persist: bool | None = None


@dataclass(frozen=True, slots=True)
class Overrides:
    current_time_at: Literal["user_turn_start"] | None = None
    include_turn_number: bool = False
    persistence: Persistence | None = None


@dataclass(frozen=True, slots=True)
class ContextPolicy:
    max_iterations: int = -1
    communication_timeout: float = 300.0
    window: JsonObject | None = None
    overrides: Overrides | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Member:
    namespace: str
    name: str
    member: str
    type: Literal["operation", "skill", "mcp"] = "operation"
    version: str
    ability_type: Literal["kernel", "external"] = "external"


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    auto_approve: tuple[str, ...] = ()
    require_approval_by_default: bool = True
    safe_extra_commands: tuple[str, ...] = ()
    safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PathRequest:
    scope: Literal["agent", "package"]
    package: str | None = None
    workspace_role: str
    subpath: str
    access: Literal["read", "write"]
    deny: bool


@dataclass(frozen=True, slots=True)
class Revision:
    template_id: str
    revision: int
    is_latest: bool
    format: str
    reference_count: int
    created_at: str
    updated_at: str
    archived_at: str | None


@dataclass(frozen=True, slots=True)
class TemplateSummary(Revision):
    metadata: SummaryMetadata


@dataclass(frozen=True, slots=True)
class TemplateDetail(Revision):
    metadata: Metadata
    model: Model
    prompt: Prompt
    context_policy: ContextPolicy
    available_members: tuple[Member, ...]
    permission_request: PermissionRequest
    path_request: tuple[PathRequest, ...]


@dataclass(frozen=True, slots=True)
class MemberSnapshot:
    template_id: str
    revision: int
    is_latest: bool
    available_members: tuple[Member, ...]


@dataclass(frozen=True, slots=True)
class CreateConfig:
    """保持原始创建请求的缺省语义，不能用补齐的快照计算幂等键。"""

    metadata: Metadata
    model: Model | None = None
    prompt: Prompt | None = None
    context_policy: ContextPolicy | None = None
    available_members: tuple[Member, ...] | None = None
    permission_request: PermissionRequest | None = None
    path_request: tuple[PathRequest, ...] = ()


@dataclass(frozen=True, slots=True)
class UpdateConfig:
    """元数据按字段更新，其他配置按组替换。"""

    title: str | None = None
    description: str | None = None
    tags: tuple[str, ...] | None = None
    icon: str | None = None
    deprecated: bool | None = None
    model: Model | None = None
    prompt: Prompt | None = None
    context_policy: ContextPolicy | None = None
    available_members: tuple[Member, ...] | None = None
    permission_request: PermissionRequest | None = None
    path_request: tuple[PathRequest, ...] | None = None


@dataclass(frozen=True, slots=True)
class TemplateWrite(CommandResult):
    """本次是否产生写入与返回的业务详情相互独立。"""

    value: TemplateDetail
