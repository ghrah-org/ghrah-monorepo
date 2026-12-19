"""模板快照与 Core 之间的不可变能力引用和创建载荷。"""

from dataclasses import dataclass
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
class CorePayload:
    request_id: str
    name: str
    model_endpoint: str | None
    system_prompt: str
    max_iterations: int
    communication_timeout: int | float
    abilities: tuple[AbilityRef, ...]
    visible_abilities: tuple[AbilityRef, ...]
