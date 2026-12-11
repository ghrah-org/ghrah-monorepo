"""校验实例级 Agent 模板的可编辑配置。"""

from __future__ import annotations

from typing import Annotated, Literal

from ghrah.ability.binding_policy import indexed_bindings
from ghrah.ability.records import ToolRef
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
ENDPOINT_NAME_LIMIT = 256


def is_endpoint_name(name: str) -> bool:
    """检查能作为 Project Agent 端点引用的原始名称。"""
    return (
        bool(name.strip())
        and len(name) <= ENDPOINT_NAME_LIMIT
        and not any(char in name for char in "\r\n\0")
    )


class AbilityReference(BaseModel):
    """模板保存能力目录中的精确成员引用。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    package: Label
    version: Label
    member: Label
    kind: Literal["operation", "skill"]
    default_binding: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def ref(self) -> ToolRef:
        """返回模板成员的精确 Core 引用。"""
        return ToolRef(self.package, self.version, self.member)

    @model_validator(mode="after")
    def validate_default_binding(self) -> AbilityReference:
        """校验默认别名只用于 Operation。"""
        if self.kind != "operation" and self.default_binding is not None:
            raise ValueError("只有 Operation 可以配置默认工具")
        return self

    @field_validator("kind", mode="before")
    @classmethod
    def normalize_kind(cls, value: object) -> object:
        """把已有 MCP 模板修订读为 Operation 引用。"""
        return "operation" if value == "mcp" else value


class TemplateContent(BaseModel):
    """插入修订时保存的配置快照。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(default="", max_length=160)
    description: str = Field(default="", max_length=1000)
    tags: list[Label] = Field(default_factory=list, max_length=48)
    deprecated: bool = False
    endpoint_name: str | None = None
    system_prompt: str = Field(default="", max_length=24000)
    max_iterations: int = Field(default=-1, ge=-1)
    communication_timeout: float = Field(default=300, ge=-1, allow_inf_nan=False)
    abilities: list[AbilityReference] = Field(default_factory=list, max_length=300)

    @field_validator("endpoint_name")
    @classmethod
    def validate_endpoint_name(cls, value: str | None) -> str | None:
        """保留 Agentconf 的精确名称，供运行时查询。"""
        if value is not None and not is_endpoint_name(value):
            raise ValueError("模型端点名须为 1 至 256 个字符的单行文本")
        return value

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, value: list[str]) -> list[str]:
        """保持旧版标签的唯一排序。"""
        return sorted(set(value))

    @model_validator(mode="after")
    def validate_snapshot(self) -> TemplateContent:
        """限制快照体积，并校验每个成员只出现一次。"""
        keys = {(item.package, item.version, item.member) for item in self.abilities}
        if len(keys) != len(self.abilities):
            raise ValueError("能力成员重复")
        indexed_bindings(
            tuple(
                (item.default_binding, item.ref)
                for item in self.abilities
                if item.default_binding is not None
            )
        )
        if len(self.model_dump_json().encode("utf-8")) > 36000:
            raise ValueError("模板配置超过允许大小")
        return self


class TemplateCreate(TemplateContent):
    """建立模板时确定日后保持稳定的身份。"""

    namespace: str = Field(max_length=100, pattern=r"^[a-z][a-z0-9_.]*[a-z0-9]$")
    name: str = Field(max_length=100, pattern=r"^[a-z][a-z0-9_]*$")
