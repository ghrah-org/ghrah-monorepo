"""从节点配置和历史根重建分支执行配置。"""

from dataclasses import dataclass
from typing import Literal

from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.validation import identifier, text_value
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

_FORMAT_VERSION = 3
type ToolMode = Literal["inherit", "override", "text_only"]


class BranchBinding(BaseModel):
    """模型工具名和该工具对应的成员版本。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: StrictStr
    ref: ToolRef
    binding_id: StrictStr | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("name")
    @classmethod
    def valid_name(cls, name: str) -> str:
        """核对可持久绑定的工具名。"""
        identifier(name, "工具绑定名")
        return name


class BranchToolChoice(BaseModel):
    """选择一个获授权的受管工具，可指定或复用 Agent 工具名。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    ref: ToolRef
    name: StrictStr | None = None
    binding_id: StrictStr | None = Field(default=None, exclude_if=lambda value: value is None)


class BranchConfiguration(BaseModel):
    """一次配置提交采用的模型、能力和轮次参数。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    model_endpoint: StrictStr | None
    system_prompt: StrictStr
    max_iterations: StrictInt = Field(ge=-1, le=2**63 - 1)
    communication_timeout: float = Field(strict=True, ge=-1, allow_inf_nan=False)
    abilities: tuple[ToolRef, ...]
    bindings: tuple[BranchBinding, ...]
    tool_mode: ToolMode = "override"
    model_options: ModelOptions = Field(
        default_factory=ModelOptions, exclude_if=lambda options: not options.model_fields_set
    )

    @field_validator("model_endpoint")
    @classmethod
    def valid_endpoint(cls, endpoint: str | None) -> str | None:
        """核对模型端点引用。"""
        if endpoint is not None:
            text_value(endpoint, "模型端点", max_length=256)
        return endpoint

    @field_validator("system_prompt")
    @classmethod
    def valid_prompt(cls, prompt: str) -> str:
        """校验提示词编码。"""
        text_value(prompt, "系统提示词", max_length=None, allow_blank=True)
        return prompt

    @field_validator("abilities")
    @classmethod
    def valid_abilities(cls, abilities: tuple[ToolRef, ...]) -> tuple[ToolRef, ...]:
        """一个成员版本在配置中只出现一次。"""
        if len(set(abilities)) != len(abilities):
            raise ValueError("能力引用重复")
        return abilities

    @field_validator("bindings")
    @classmethod
    def valid_bindings(cls, bindings: tuple[BranchBinding, ...]) -> tuple[BranchBinding, ...]:
        """工具表中的每个名字都有唯一绑定。"""
        if len({binding.name for binding in bindings}) != len(bindings):
            raise ValueError("工具绑定名重复")
        return bindings


type ConfigurationOrigin = Literal["default", "migration", "node"]


@dataclass(frozen=True, slots=True)
class ConfigurationSnapshot:
    """某个分支头的有效配置与可复核的来源。"""

    branch_id: str
    head_node_id: str
    source_node_id: str
    origin: ConfigurationOrigin
    configuration: BranchConfiguration
    defaults: tuple[BranchBinding, ...] = ()
    shared: bool = False

    def for_admission(self) -> BranchConfiguration:
        """在其他分支的基点上按已保存的默认绑定解析首次声明。"""
        config = self.configuration
        if not self.shared or config.tool_mode != "inherit":
            return config
        return config.model_copy(
            update={
                "tool_mode": "override",
                "bindings": self.defaults,
                "abilities": tuple(
                    dict.fromkeys((*config.abilities, *(b.ref for b in self.defaults)))
                ),
            }
        )

    def wire(self) -> dict:
        """返回分支配置管理面需要的字段。"""
        return {
            "branch_id": self.branch_id,
            "head_node_id": self.head_node_id,
            "source_node_id": self.source_node_id,
            "origin": self.origin,
            "format_version": _FORMAT_VERSION,
            "configuration": self.configuration.model_dump(mode="json"),
        }
