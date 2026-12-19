"""验证公开输入冻结、上下文身份、作用域和分派前拒绝。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.entity import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO
from ghrah_subject.entity.common import CallContext
from ghrah_subject.entity.project_agents import ProjectAgent
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.routing.dispatch import Dispatcher
from ghrah_subject.routing.facades.project_agents import ProjectAgentFacade
from ghrah_subject.routing.facades.templates import TemplateFacade
from ghrah_subject.storage import SubjectError, open_database

ARGS = dict(
    request_id="a", project_id="a" * 32, template_id="b" * 32, template_revision=2, name="项目助手"
)
ACTION = "project_agent_create"


def test_public_input_is_frozen_and_excludes_identity():
    dto = ProjectAgentCreateInputDTO(**ARGS)
    assert dto.description == "" and dto.abilities is None
    assert set(dto.__dataclass_fields__) == set(ARGS) | {"description", "abilities"}
    with pytest.raises(AttributeError):
        dto.name = "改名"
    with pytest.raises(TypeError):
        ProjectAgentCreateInputDTO(principal="alice", **ARGS)


async def test_context_and_scoped_input_are_checked_before_call(tmp_path):
    service = AsyncMock()
    row = ProjectAgent("c" * 32, "a" * 32, "b" * 32, 2, "项目助手", "", 0, False)
    service.create.return_value = ProjectAgentCreateOutputDTO(row, True)
    with open_database(tmp_path / "subject.db") as db:
        dispatcher = Dispatcher(
            {
                TemplateFacade: None,
                ProjectAgentFacade: ProjectAgentFacade(service),
                **room_queries(db).bindings(True),
            }
        )
        protocol = ProjectProtocol(
            db,
            data_dir=tmp_path,
            agent_management=(None, "core", {"path": "", "token": ""}),
            dispatcher=dispatcher,
        )
        ctx = SimpleNamespace(principal="alice", invocation_id="call", deadline=None)
        scoped = "/projects/" + ARGS["project_id"] + "/agents"
        short = {k: v for k, v in ARGS.items() if k != "project_id"}
        try:
            for path, body in [
                ("/browser", short),
                (scoped, {**ARGS, "project_id": "d" * 32}),
                ("/browser", {**ARGS, "unknown": 1}),
                ("/browser", {**ARGS, "principal": "other"}),
                (scoped, {**short, "agent_id": "a" * 32}),
                (scoped, {**short, "template_revision": True}),
                (
                    scoped,
                    {
                        **short,
                        "abilities": [
                            dict(package="a", version="1", member="b", kind="operation", extra=1)
                        ],
                    },
                ),
            ]:
                with pytest.raises(SubjectError) as exc:
                    await protocol.invoke(path, ctx, ACTION, body)
                assert exc.value.code == "INVALID_ARGUMENT"
            service.create.assert_not_awaited()
            result = await protocol.invoke(scoped, ctx, ACTION, short)
            service.create.assert_awaited_once_with(
                CallContext("alice", scoped, "call", None), ProjectAgentCreateInputDTO(**ARGS)
            )
            assert result.value["agent_id"] == row.agent_id and "deletion_state" not in result.value
        finally:
            protocol.attachments.close()
            protocol.appearance.close()
