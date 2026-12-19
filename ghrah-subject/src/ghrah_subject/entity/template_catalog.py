"""目录条目与展示投影，候选项不表示已授权。"""

from dataclasses import dataclass
from typing import Literal

FORMAT = "ghrah.agent-template-member-options.v1"


@dataclass(frozen=True, slots=True)
class EndpointPage:
    items: tuple[str, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class Version:
    version: str
    is_latest: bool
    problem: str | None


@dataclass(frozen=True, slots=True)
class Group:
    namespace: str
    name: str
    full_name: str
    title: str
    ability_type: Literal["kernel", "external"]
    versions: tuple[Version, ...]


@dataclass(frozen=True, slots=True)
class Candidate:
    package: str
    version: str
    member: str
    description: str
    kind: Literal["operation", "skill"]
    member_source: str | None


@dataclass(frozen=True, slots=True)
class AbilitySnapshot:
    groups: tuple[Group, ...]
    entries: tuple[Candidate, ...]


@dataclass(frozen=True, slots=True)
class OptionMember:
    key: str
    member: str
    type: Literal["operation", "skill", "mcp"]
    description: str


@dataclass(frozen=True, slots=True)
class OptionVersion:
    key: str
    label: str
    recorded_version: str
    is_latest: bool
    selectable: bool
    problem: str | None
    operations: tuple[OptionMember, ...]
    skills: tuple[OptionMember, ...]


@dataclass(frozen=True, slots=True)
class Package:
    namespace: str
    name: str
    full_name: str
    title: str
    ability_type: Literal["kernel", "external"]
    versions: tuple[OptionVersion, ...]


@dataclass(frozen=True, slots=True)
class OptionPage:
    format: str
    items: tuple[Package, ...]
    next_cursor: str | None
