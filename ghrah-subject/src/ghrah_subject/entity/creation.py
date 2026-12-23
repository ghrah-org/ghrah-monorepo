"""项目创建意图与受信创建回执，均不直接暴露给调用者。"""

from dataclasses import dataclass
from typing import Literal

from .agent_assembly import AbilityRef, CorePayload
from .common import SubjectError
from .project_agents import ProjectAgent

type Effect = Literal["NO_EFFECT", "UNKNOWN", "EFFECT_OCCURRED"]


class CreationError(SubjectError):
    """携带本次调用已经观察到的效果。"""

    def __init__(self, code: str, message: str, effect: Effect) -> None:
        super().__init__(code, message)
        self.effect = effect


@dataclass(frozen=True, slots=True)
class CreationInput:
    project_id: str
    template_id: str
    template_revision: int
    name: str
    description: str
    abilities: tuple[AbilityRef, ...]


@dataclass(frozen=True, slots=True)
class Intent:
    principal: str
    request_id: str
    identity: CreationInput
    payload: CorePayload


@dataclass(frozen=True, slots=True)
class Accepted:
    intent: Intent
    created: bool
    relation: ProjectAgent | None = None


@dataclass(frozen=True, slots=True)
class CoreReceipt:
    request_id: str
    agent_id: str
    effect: Effect


@dataclass(frozen=True, slots=True)
class CommittedCreation:
    """只读查证不携带本次创建的写入证据。"""

    request_id: str
    agent_id: str
    retirement_state: Literal["live", "retiring", "retired"]


@dataclass(frozen=True, slots=True)
class StoredIntent:
    """保留历史请求的编码一致性，避免解码默认值改变同号比较。"""

    intent: Intent
    agent_id: str | None
    canonical_input: bool


@dataclass(frozen=True, slots=True)
class CreationState:
    """从同一份快照读取请求、归档及登记状态。"""

    intent: Intent
    agent_id: str | None
    project_archived: bool
    template_archived: bool
