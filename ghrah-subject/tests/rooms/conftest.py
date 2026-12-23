"""为每个场景单独创建 Subject 主库和 Core，使用原始登记路径构造不同身份。"""

from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest
from ghrah.ability_management.ability_api import AbilityApi
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.core import Core, open_core
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.bootstrap.composition import creation_registry
from ghrah_subject.bootstrap.rooms import room_commands
from ghrah_subject.entity import ProjectAgentCreateInputDTO
from ghrah_subject.entity.creation import CoreReceipt
from ghrah_subject.entity.room_directory import RoomCreateInputDTO
from ghrah_subject.projects import Projects
from ghrah_subject.serialization import encode
from ghrah_subject.storage import open_database
from template_fixture import TemplateFixture

from .host import SubjectHarness


@dataclass(frozen=True)
class Sample:
    path: Path
    project: str
    foreign: str
    room: str
    other: str
    agent: str
    branch: str
    archived: str
    deleting: str
    outsider: str

    @property
    def scope(self) -> dict:
        return {"project_id": self.project, "room_id": self.room}

    @property
    def target(self) -> dict:
        return {**self.scope, "agent_id": self.agent}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    with open_core(tmp_path / "core.sqlite3") as instance:
        yield instance


@pytest.fixture
def library(core: Core) -> Iterator[AbilityLibrary]:
    with closing(AbilityLibrary(core, None, core_tools)) as catalog:
        yield catalog


@pytest.fixture
def management(core: Core, library: AbilityLibrary) -> AgentManagement:
    return AgentManagement(core, library)


@pytest.fixture
def sample(tmp_path: Path, core: Core, management: AgentManagement) -> Sample:
    path = tmp_path / "project.sqlite3"
    with open_database(path) as db:
        projects = Projects(db)
        project, foreign = (
            projects.create("owner", request_id=name, name=name).value["project_id"]
            for name in ("one", "two")
        )
        rooms = room_commands(db)
        room, other = (
            rooms.create("owner", RoomCreateInputDTO(project, key, name)).value.room_id
            for key, name in (("first", "甲室"), ("second", "乙室"))
        )
        template = (
            TemplateFixture(db)
            .create(
                "owner",
                request_id="template",
                config={"metadata": {"namespace": "demo", "name": "author"}},
            )
            .value
        )
        registry = creation_registry(db)
        agents = {}
        for key in ("registered", "pending", "archived", "deleting", "foreign"):
            request = ProjectAgentCreateInputDTO(
                key, foreign if key == "foreign" else project, template["template_id"], 1, key
            )
            intent = registry.accept("owner", request).intent
            if key == "pending":
                continue
            value, created = management.create(SUBJECT_PRINCIPAL, **encode(intent.payload))
            assert created
            agents[key] = value["agent_id"]
            registry.register(
                intent, CoreReceipt(value["request_id"], value["agent_id"], "EFFECT_OCCURRED")
            )
        AgentStore(db).archive(
            project_id=project, agent_id=agents["archived"], expected_revision=0, archived=True
        )
        db.execute("INSERT INTO agent_deletions(agent_id) VALUES (?)", (agents["deleting"],))
        agent = agents["registered"]
        return Sample(
            path,
            project,
            foreign,
            room,
            other,
            agent,
            core.messages.default_target(agent).branch_id,
            agents["archived"],
            agents["deleting"],
            agents["foreign"],
        )


@pytest.fixture
def host(
    sample: Sample, core: Core, management: AgentManagement, library: AbilityLibrary, monkeypatch
) -> SubjectHarness:
    return SubjectHarness(sample, core, management, AbilityApi(core, library), monkeypatch)
