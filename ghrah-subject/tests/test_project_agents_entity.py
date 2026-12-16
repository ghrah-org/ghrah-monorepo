"""验证项目 Agent 创建接口通过 entity DTO 接收全部参数。"""

from inspect import Parameter, signature
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from ghrah_kernel.kernel_client import KernelClient
from ghrah_subject.entity import ProjectAgentCreateDTO
from ghrah_subject.project_agents import ProjectAgents
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.storage import SubjectError, Write, open_database


def test_project_agent_create_dto_declares_documented_input_fields():
    fields = ProjectAgentCreateDTO.__dataclass_fields__
    assert list(fields) == [
        "principal",
        "request_id",
        "project_id",
        "template_id",
        "template_revision",
        "name",
        "description",
        "abilities",
    ]
    assert fields["description"].default == ""
    assert fields["abilities"].default is None
    dto = ProjectAgentCreateDTO(
        principal="alice",
        request_id="request",
        project_id="project",
        template_id="template",
        template_revision=2,
        name="项目助手",
    )
    with pytest.raises(AttributeError):
        dto.name = "改名"
    with pytest.raises(TypeError):
        ProjectAgentCreateDTO(  # type: ignore[call-arg]
            request_id="request",
            project_id="project",
            template_id="template",
            template_revision=2,
            name="项目助手",
        )


@pytest.mark.asyncio
async def test_project_agents_create_unpacks_only_the_entity_as_input():
    parameters = tuple(signature(ProjectAgents.create).parameters.values())
    assert len(parameters) == 2  # self 与 dto
    assert parameters[1].name == "dto"
    assert parameters[1].annotation is ProjectAgentCreateDTO
    assert parameters[1].kind is Parameter.POSITIONAL_OR_KEYWORD

    dto = ProjectAgentCreateDTO(
        principal="alice",
        request_id="request",
        project_id="project",
        template_id="template",
        template_revision=2,
        name="项目助手",
        description="负责整理资料",
        abilities=[{"member": "read_file"}],
    )
    payload = {"request_id": "request", "name": "项目助手"}
    write = Write({"agent_id": "agent"}, True)
    service = SimpleNamespace(
        _store=Mock(prepare=Mock(return_value=(payload, None)), finish=Mock(return_value=write)),
        _core=AsyncMock(return_value={"request_id": "request", "agent_id": "agent"}),
    )
    assert await ProjectAgents.create(service, dto) is write
    service._store.prepare.assert_called_once_with(
        "alice", "request", "project", "template", 2, "项目助手", "负责整理资料", dto.abilities
    )
    service._core.assert_awaited_once_with("agent_create", payload)
    service._store.finish.assert_called_once_with("request", "agent")


@pytest.mark.asyncio
async def test_project_protocol_assembles_authenticated_fields_into_dto(tmp_path, monkeypatch):
    captured = []

    async def create(self, dto: ProjectAgentCreateDTO) -> Write:
        captured.append(dto)
        return Write({"name": dto.name}, True)

    monkeypatch.setattr(ProjectAgents, "create", create)
    arguments = {
        "request_id": "request",
        "project_id": "project",
        "template_id": "template",
        "template_revision": 2,
        "name": "项目助手",
    }
    with open_database(tmp_path / "subject.sqlite3") as db:
        protocol = ProjectProtocol(
            db,
            data_dir=tmp_path,
            agent_management=(
                Mock(spec=KernelClient),
                "core-abilities",
                {"path": "unused", "token": "unused"},
            ),
        )
        context = SimpleNamespace(principal="alice")
        result = await protocol.invoke("/browser", context, "project_agent_create", arguments)
        assert result == Write({"name": "项目助手"}, True)
        assert captured == [
            ProjectAgentCreateDTO(principal="alice", description="", abilities=None, **arguments)
        ]
        for invalid in (
            {key: value for key, value in arguments.items() if key != "name"},
            {**arguments, "unknown": True},
            {**arguments, "principal": "mallory"},
        ):
            with pytest.raises(SubjectError) as error:
                await protocol.invoke("/browser", context, "project_agent_create", invalid)
            assert error.value.code == "INVALID_ARGUMENT"
        assert len(captured) == 1
