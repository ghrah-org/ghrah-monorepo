"""模板快照与 Core 之间的不可变能力引用和创建载荷。"""

from dataclasses import dataclass, field
from typing import Literal

type Kind = Literal["operation", "skill", "mcp"]


@dataclass(frozen=True, slots=True, order=True)
class AbilityRef:
    package: str
    version: str
    member: str
    kind: Kind


@dataclass(frozen=True, slots=True)
class SelectedMember:
    namespace: str
    name: str
    member: str
    type: Kind
    version: str | None
    ability_type: Literal["kernel", "external"]


@dataclass(frozen=True, slots=True)
class CreationModelOptions:
    """仅包含创建时支持的模型参数，空值在跨组件编码时省略。"""

    temperature: float | None = field(default=None, metadata={"omit_none": True})
    top_p: float | None = field(default=None, metadata={"omit_none": True})
    top_k: int | None = field(default=None, metadata={"omit_none": True})
    max_output_tokens: int | None = field(default=None, metadata={"omit_none": True})


@dataclass(frozen=True, slots=True)
class CorePayload:
    request_id: str
    name: str
    model_endpoint: str | None
    system_prompt: str
    max_iterations: int
    communication_timeout: int | float
    abilities: tuple[AbilityRef, ...]
    visible_abilities: tuple[AbilityRef, ...]
    model_options: CreationModelOptions | None = field(default=None, metadata={"omit_none": True})
