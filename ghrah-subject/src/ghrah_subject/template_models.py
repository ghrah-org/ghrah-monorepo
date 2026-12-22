"""校验实例级 Agent 模板的七组配置与协议输入。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
TEMPLATE_FORMAT = "ghrah.agent-templates.v1"
ENDPOINT_NAME_LIMIT = 256


def is_endpoint_name(name: str) -> bool:
    """检查能作为 Project Agent 端点引用的原始名称。"""
    return (
        bool(name.strip())
        and len(name) <= ENDPOINT_NAME_LIMIT
        and not any(char in name for char in "\r\n\0")
    )


class _FrozenModel(BaseModel):
    """模板配置只允许契约字段，落库后以不可变值对象传递。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentTemplateMetadata(_FrozenModel):
    """模板的稳定身份与展示元数据。"""

    namespace: str = Field(max_length=100, pattern=r"^[a-z][a-z0-9_.]*[a-z0-9]$")
    name: str = Field(max_length=100, pattern=r"^[a-z][a-z0-9_]*$")
    title: str = Field(default="", max_length=160)
    description: str = Field(default="", max_length=1000)
    tags: list[Label] = Field(default_factory=list, max_length=48)
    icon: str = Field(default="", max_length=256)
    deprecated: bool = False

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, value: list[str]) -> list[str]:
        """标签去重并按字典序保存，保证同义输入落库稳定。"""
        return sorted(set(value))


class AgentTemplateModel(_FrozenModel):
    """模型端点引用，不保存任何凭据。"""

    endpoint_name: str | None = None
    model_overrides: dict[str, Any] | None = None

    @field_validator("endpoint_name")
    @classmethod
    def validate_endpoint_name(cls, value: str | None) -> str | None:
        """端点名提供时须为非空单行文本，并保留精确名称。"""
        if value is not None and not is_endpoint_name(value):
            raise ValueError("模型端点名须为 1 至 256 个字符的单行文本")
        return value


class AgentTemplatePrompt(_FrozenModel):
    """模板保存的系统提示词。"""

    system_prompt: str = Field(default="", max_length=24000)


class AgentTemplatePersistence(_FrozenModel):
    """上下文持久化策略的覆盖项。"""

    type: str | None = None
    compress: bool | None = None
    auto_persist: bool | None = None


class AgentTemplateContextOverrides(_FrozenModel):
    """上下文运行选项覆盖。"""

    current_time_at: Literal["user_turn_start"] | None = None
    include_turn_number: bool = False
    persistence: AgentTemplatePersistence | None = None


class AgentTemplateContextPolicy(_FrozenModel):
    """迭代、超时及可选上下文策略。"""

    max_iterations: int = Field(default=-1, ge=-1)
    communication_timeout: float = Field(default=300.0, ge=-1, allow_inf_nan=False)
    window: dict[str, Any] | None = None
    overrides: AgentTemplateContextOverrides | None = None


class AgentTemplateMember(_FrozenModel):
    """模板选中的一个成员身份引用；定义由启动 Agent 时解析。"""

    namespace: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    member: Label
    type: Literal["operation", "skill", "mcp"] = "operation"
    version: str
    ability_type: Literal["kernel", "external"] = "external"

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_kernel_version(cls, value: Any) -> Any:
        """旧修订未记录内核版本，读取和重写时按其实际启动版本 0.1.0 归一。"""
        if (
            isinstance(value, dict)
            and value.get("ability_type") == "kernel"
            and value.get("version") is None
        ):
            return {**value, "version": "0.1.0"}
        return value

    @model_validator(mode="after")
    def validate_shape(self) -> AgentTemplateMember:
        """成员必须是所属包的三段全名，内核与外部成员都记录精确版本。"""
        parts = self.member.split(".")
        if len(parts) != 3 or parts[0] != self.namespace or parts[1] != self.name:
            raise ValueError(
                "member 必须是 <namespace>.<ability_name>.<member_name>"
                f"（={self.namespace}.{self.name}.<key>），当前是 {self.member!r}"
            )
        if not self.version or not self.version.strip():
            raise ValueError("成员必须明确指定版本")
        if self.version != self.version.strip():
            raise ValueError("成员版本不得包含首尾空白")
        return self


class AgentTemplatePermissionRequest(_FrozenModel):
    """模板申请的工具审批策略覆盖。"""

    auto_approve: list[Label] = Field(default_factory=list, max_length=300)
    require_approval_by_default: bool = True
    safe_extra_commands: list[Label] = Field(default_factory=list, max_length=300)
    safe_extra_sub_commands: list[tuple[Label, list[str]]] | None = None

    @field_validator("safe_extra_sub_commands", mode="before")
    @classmethod
    def coerce_pairs(cls, value: Any) -> Any:
        """把 JSON 二元数组转为元组，内存模型保持不可变配对语义。"""
        if isinstance(value, list):
            return [tuple(item) if isinstance(item, list) else item for item in value]
        return value


class AgentTemplatePathRequest(_FrozenModel):
    """模板申请的读写路径范围。"""

    scope: Literal["agent", "package"]
    package: str | None = None
    workspace_role: str = Field(min_length=1, max_length=128)
    subpath: str = Field(min_length=1, max_length=1024)
    access: Literal["read", "write"]
    deny: bool

    @field_validator("subpath")
    @classmethod
    def validate_subpath(cls, value: str) -> str:
        """路径必须是工作区内的相对路径，不解析或改写入参。"""
        normalized = value.replace("\\", "/")
        if normalized.startswith("/") or (len(normalized) > 1 and normalized[1] == ":"):
            raise ValueError("subpath 必须是 workspace 内相对路径")
        if any(part == ".." for part in normalized.split("/")):
            raise ValueError("subpath 不得包含 ..")
        return value

    @model_validator(mode="after")
    def validate_scope(self) -> AgentTemplatePathRequest:
        """包级申请必须指定包，Agent 级申请不得带包名。"""
        if self.scope == "package" and not self.package:
            raise ValueError("scope=package 时 package 必填")
        if self.scope == "agent" and self.package is not None:
            raise ValueError("scope=agent 时 package 必须为 null")
        return self


class AgentTemplateConfig(_FrozenModel):
    """一个模板修订完整的七组持久化配置。"""

    metadata: AgentTemplateMetadata
    model: AgentTemplateModel = Field(default_factory=AgentTemplateModel)
    prompt: AgentTemplatePrompt = Field(default_factory=AgentTemplatePrompt)
    context_policy: AgentTemplateContextPolicy = Field(default_factory=AgentTemplateContextPolicy)
    available_members: list[AgentTemplateMember] = Field(default_factory=list, max_length=300)
    permission_request: AgentTemplatePermissionRequest = Field(
        default_factory=AgentTemplatePermissionRequest
    )
    path_request: list[AgentTemplatePathRequest] = Field(default_factory=list, max_length=300)

    @field_validator("available_members")
    @classmethod
    def normalize_members(cls, value: list[AgentTemplateMember]) -> list[AgentTemplateMember]:
        """按成员全名排序，拒绝重复成员，并限制每个能力包只使用一个版本。"""
        names = [item.member for item in value]
        if len(set(names)) != len(names):
            raise ValueError("模板成员重复")
        versions: dict[str, str] = {}
        for item in value:
            package = item.namespace + "." + item.name
            if package in versions and versions[package] != item.version:
                raise PydanticCustomError(
                    "template_version_conflict",
                    "同一能力包在模板中只能使用一个版本：{package}",
                    {"package": package},
                )
            versions[package] = item.version
        return sorted(
            value, key=lambda item: (item.namespace, item.name, item.member, item.version)
        )

    @field_validator("path_request")
    @classmethod
    def normalize_paths(
        cls, value: list[AgentTemplatePathRequest]
    ) -> list[AgentTemplatePathRequest]:
        """规范路径声明顺序，并拒绝同一工作区路径的重复申请。"""
        keys = []
        for item in value:
            key = (item.scope, item.package or "", item.workspace_role, item.subpath)
            if key in keys:
                raise ValueError("同一工作区路径只能声明一次")
            keys.append(key)
        return sorted(
            value,
            key=lambda item: (
                item.scope,
                item.package or "",
                item.workspace_role,
                item.subpath,
                item.access,
            ),
        )

    @model_validator(mode="after")
    def validate_size(self) -> AgentTemplateConfig:
        """限制整份配置大小，防止单行快照无界增长。"""
        if len(self.model_dump_json().encode("utf-8")) > 36000:
            raise ValueError("模板配置超过允许大小")
        return self

    def document(self) -> dict[str, Any]:
        """返回可写入 JSON 列或协议响应的七组嵌套视图。"""
        return self.model_dump(mode="json")


class AgentTemplateCreateRequest(_FrozenModel):
    """创建模板：只强制 metadata 中的 namespace 与 name。"""

    metadata: AgentTemplateMetadata
    model: AgentTemplateModel | None = None
    prompt: AgentTemplatePrompt | None = None
    context_policy: AgentTemplateContextPolicy | None = None
    available_members: list[AgentTemplateMember] | None = None
    permission_request: AgentTemplatePermissionRequest | None = None
    path_request: list[AgentTemplatePathRequest] = Field(default_factory=list)


class AgentTemplateUpdateRequest(_FrozenModel):
    """更新模板：展示字段按子字段 patch，其余组整组替换。"""

    title: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=1000)
    tags: list[Label] | None = Field(default=None, max_length=48)
    icon: str | None = Field(default=None, max_length=256)
    deprecated: bool | None = None
    model: AgentTemplateModel | None = None
    prompt: AgentTemplatePrompt | None = None
    context_policy: AgentTemplateContextPolicy | None = None
    available_members: list[AgentTemplateMember] | None = Field(default=None, max_length=300)
    permission_request: AgentTemplatePermissionRequest | None = None
    path_request: list[AgentTemplatePathRequest] | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def require_one_field(self) -> AgentTemplateUpdateRequest:
        """至少提供一个可写字段；显式 null 不构成整组替换。"""
        if not any(getattr(self, name) is not None for name in type(self).model_fields):
            raise ValueError("至少提供一个可写字段")
        return self
