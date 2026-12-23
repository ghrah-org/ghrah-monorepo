"""公开投影拒绝不合约的门面结果，并保留命令的提交证据。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.bootstrap import provider_host
from ghrah_subject.bootstrap.rooms import room_commands
from ghrah_subject.entity.common import CallContext
from ghrah_subject.entity.room_directory import (
    MemberSummary,
    RoomCreateOutputDTO,
    RoomGetOutputDTO,
    RoomRecord,
)
from ghrah_subject.entity.room_dispatch import ArchiveReceipt, RoomChatArchiveOutputDTO
from ghrah_subject.entity.template_config import TemplateWrite
from ghrah_subject.projects import Projects
from ghrah_subject.routing.dispatch import Dispatcher
from ghrah_subject.routing.facades.room_chat import RoomChatFacade
from ghrah_subject.routing.facades.templates import TemplateFacade
from ghrah_subject.routing.routes import ROUTES, RoomDirectoryFacade
from ghrah_subject.storage import open_database

CTX = CallContext("reader", "/browser", "i", None)


def _dispatcher(result):
    facades = {r.facade: None for r in ROUTES}
    facades[RoomDirectoryFacade] = RoomDirectoryFacade(
        SimpleNamespace(get=lambda *_: result), SimpleNamespace(create=lambda *_: result)
    )
    return Dispatcher(facades)


@pytest.mark.parametrize(
    "revision,summary", [("1", None), (True, None), (1, MemberSummary("2", ()))]
)
async def test_invalid_public_read_is_a_provider_fault(revision, summary):
    dto = RoomGetOutputDTO("r", "p", "name", False, revision, summary)
    with pytest.raises(ProviderFault) as error:
        await provider_host.invoke_project(
            _dispatcher(dto), CTX, "room_get", {"project_id": "p", "room_id": "r"}
        )
    assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", "NO_EFFECT")


@pytest.mark.parametrize(
    "changed,effect",
    [("false", "UNKNOWN"), (0, "UNKNOWN"), (True, "EFFECT_OCCURRED"), (False, "NO_EFFECT")],
)
async def test_projection_failure_keeps_write_evidence(changed, effect, monkeypatch):
    dto = RoomCreateOutputDTO(RoomRecord("r", "p", "name", False, 1), changed)

    def broken(_):
        raise ValueError("private")

    if type(changed) is bool:
        monkeypatch.setattr(provider_host, "encode", broken)
    with pytest.raises(ProviderFault) as error:
        await provider_host.invoke_project(
            _dispatcher(dto),
            CTX,
            "room_create",
            {"project_id": "p", "request_id": "q", "name": "name"},
        )
    assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", effect)
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "changed,effect,expected",
    [(True, "invalid", "UNKNOWN"), ("false", "EFFECT_OCCURRED", "EFFECT_OCCURRED")],
)
async def test_bad_chat_receipt_never_loses_known_effect(changed, effect, expected):
    output = RoomChatArchiveOutputDTO(ArchiveReceipt(changed), effect)
    facades = {r.facade: None for r in ROUTES}
    facades[RoomChatFacade] = RoomChatFacade(
        SimpleNamespace(archive=AsyncMock(return_value=output))
    )
    with pytest.raises(ProviderFault) as error:
        await provider_host.invoke_project(
            Dispatcher(facades),
            CTX,
            "room_chat_archive_history",
            {"project_id": "p", "room_id": "r"},
        )
    assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", expected)


@pytest.mark.parametrize("changed,effect", [(1, "UNKNOWN"), (True, "EFFECT_OCCURRED")])
async def test_template_output_fault_is_not_an_input_error(changed, effect):
    facades = {r.facade: None for r in ROUTES}
    commands = SimpleNamespace(archive=lambda *_: TemplateWrite(None, changed))
    facades[TemplateFacade] = TemplateFacade(None, None, commands)
    with pytest.raises(ProviderFault) as error:
        await provider_host.invoke_template(
            Dispatcher(facades),
            CTX,
            "template_archive",
            {"template_id": "a" * 32, "expected_revision": 1},
        )
    assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", effect)


async def test_failed_encoding_after_commit_can_replay_without_second_write(tmp_path, monkeypatch):
    with open_database(tmp_path / "rooms.db") as db:
        project = Projects(db).create("reader", request_id="p", name="project").value["project_id"]
        facades = {r.facade: None for r in ROUTES}
        facades[RoomDirectoryFacade] = RoomDirectoryFacade(None, room_commands(db))
        dispatcher = Dispatcher(facades)
        args = {"project_id": project, "name": "room", "request_id": "r"}

        def broken(_):
            raise ValueError("private")

        with monkeypatch.context() as patch:
            patch.setattr(provider_host, "encode", broken)
            with pytest.raises(ProviderFault) as error:
                await provider_host.invoke_project(dispatcher, CTX, "room_create", args)
            assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", "EFFECT_OCCURRED")
        before = db.total_changes
        result = await provider_host.invoke_project(dispatcher, CTX, "room_create", args)
        assert result.changed is False and result.value["name"] == "room"
        assert db.total_changes == before
