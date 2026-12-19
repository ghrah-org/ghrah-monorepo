"""项目 Agent 创建的公开字段。调用主体仅来自受信上下文。"""

from dataclasses import dataclass, field
from typing import Literal

from .agent_assembly import AbilityRef, SelectedMember
from .common import CommandResult


@dataclass(frozen=True, slots=True)
class ProjectAgentCreateInputDTO:
    request_id: str
    project_id: str
    template_id: str
    template_revision: int
    name: str
    description: str = ""
    abilities: tuple[AbilityRef | SelectedMember, ...] | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgent:
    agent_id: str
    project_id: str
    template_id: str
    template_revision: int
    name: str
    description: str
    revision: int
    archived: bool
    deletion_state: Literal["deleting", "deleted"] | None = field(
        default=None, metadata={"omit_none": True}
    )


@dataclass(frozen=True, slots=True)
class ProjectAgentCreateOutputDTO(CommandResult):
    value: ProjectAgent
