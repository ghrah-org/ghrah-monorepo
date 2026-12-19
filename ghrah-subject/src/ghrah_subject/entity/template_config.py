"""模板配置的不可变读模型。"""

from dataclasses import dataclass
from typing import Literal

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
    title: str
    tags: tuple[str, ...]
    deprecated: bool


@dataclass(frozen=True, slots=True)
class Metadata(SummaryMetadata):
    description: str
    icon: str


@dataclass(frozen=True, slots=True)
class JsonObject:
    """只用于旧版模型与窗口扩展，以校验后的 JSON 文本保留任意层级的值。"""

    encoded: str


@dataclass(frozen=True, slots=True)
class Model:
    endpoint_name: str | None
    model_overrides: JsonObject | None


@dataclass(frozen=True, slots=True)
class Prompt:
    system_prompt: str


@dataclass(frozen=True, slots=True)
class Persistence:
    type: str | None
    compress: bool | None
    auto_persist: bool | None


@dataclass(frozen=True, slots=True)
class Overrides:
    current_time_at: Literal["user_turn_start"] | None
    include_turn_number: bool
    persistence: Persistence | None


@dataclass(frozen=True, slots=True)
class ContextPolicy:
    max_iterations: int
    communication_timeout: float
    window: JsonObject | None
    overrides: Overrides | None


@dataclass(frozen=True, slots=True)
class Member:
    namespace: str
    name: str
    member: str
    type: Literal["operation", "skill", "mcp"]
    version: str
    ability_type: Literal["kernel", "external"]


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    auto_approve: tuple[str, ...]
    require_approval_by_default: bool
    safe_extra_commands: tuple[str, ...]
    safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...] | None


@dataclass(frozen=True, slots=True)
class PathRequest:
    scope: Literal["agent", "package"]
    package: str | None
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
