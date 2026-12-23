"""内存替身和 SQLite 共用的命令规则与公开回执测试。"""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from ghrah_subject.bootstrap.composition import compose_templates, template_commands
from ghrah_subject.bootstrap.provider_host import invoke_template
from ghrah_subject.entity.common import CallContext, SubjectError
from ghrah_subject.entity.template_config import (
    CreateConfig,
    Metadata,
    Prompt,
    TemplateWrite,
    UpdateConfig,
)
from ghrah_subject.routing.dispatch import Dispatcher
from ghrah_subject.routing.facades.project_agents import ProjectAgentFacade
from ghrah_subject.routing.facades.room_attachments import RoomAttachmentFacade
from ghrah_subject.routing.facades.room_chat import RoomChatFacade
from ghrah_subject.routing.facades.room_directory import RoomDirectoryFacade
from ghrah_subject.routing.facades.room_history import RoomHistoryFacade
from ghrah_subject.routing.facades.room_members import RoomMemberFacade
from ghrah_subject.routing.facades.templates import TemplateFacade
from ghrah_subject.service.templates.commands import TemplateCommands
from ghrah_subject.storage import open_database
from jsonschema import Draft202012Validator

CTX = CallContext("observer", "/browser", "call", None)
META = Metadata("demo", "writer", tags=("b", " a ", "a"))
ARGS = CreateConfig(META, prompt=Prompt("keep"))
BODY = {"metadata": {"namespace": "demo", "name": "writer"}}


class MemoryWriter:
    """单个模板的事务替身，保存旧回执，不模拟 SQL。"""

    def __init__(self):
        self.receipts = {}
        self.current = None

    def create_once(self, key, decide):
        identity = (key.principal, key.request_id)
        if identity in self.receipts:
            args, value = self.receipts[identity]
            if key.arguments != args:
                raise SubjectError("IDEMPOTENCY_CONFLICT", "请求号冲突")
            return TemplateWrite(value, False)
        self.current = decide(self.current is not None)
        self.receipts[identity] = (key.arguments, self.current)
        return TemplateWrite(self.current, True)

    def revise(self, template_id, decide):
        assert self.current.template_id == template_id
        self.current = decide(self.current)
        return TemplateWrite(self.current, True)

    def archive(self, template_id, decide):
        assert self.current.template_id == template_id
        value = decide(self.current)
        if value is not None:
            self.current = value
        return TemplateWrite(self.current, value is not None)


@pytest.fixture(params=["memory", "sqlite"])
def commands(tmp_path, request):
    if request.param == "memory":
        yield TemplateCommands(
            MemoryWriter(), lambda: "a" * 32, iter(["one", "two", "three", "four"]).__next__
        )
    else:
        with open_database(tmp_path / "subject.db") as db:
            yield template_commands(db)


def test_replay_conflicts_and_archive_decide_on_current_revision(commands):
    first = commands.create("reader", "id", ARGS)
    ref = first.value.template_id
    assert first.changed and first.value.metadata.tags == ("a", "b")
    second = commands.update(ref, 1, UpdateConfig(title="new", tags=(), prompt=None))
    assert second.changed and second.value.revision == 2 and second.value.prompt == ARGS.prompt
    assert second.value.created_at == first.value.created_at and second.value.metadata.tags == ()
    third = commands.update(ref, 2, UpdateConfig(title="new"))
    assert third.value.revision == 3
    archive = commands.archive(ref, 3)
    assert archive.changed and archive.value.archived_at and archive.value.revision == 3
    assert commands.archive(ref, 3) == TemplateWrite(archive.value, False)
    assert commands.create("reader", "id", ARGS) == TemplateWrite(first.value, False)
    for code, operation in [
        (
            "IDEMPOTENCY_CONFLICT",
            lambda: commands.create("reader", "id", replace(ARGS, prompt=None)),
        ),
        ("CONFLICT", lambda: commands.create("reader", "other", ARGS)),
        ("CONFLICT", lambda: commands.create("other", "id", ARGS)),
        ("REVISION_CONFLICT", lambda: commands.update(ref, 2, UpdateConfig(title="old"))),
        ("REVISION_CONFLICT", lambda: commands.archive(ref, 2)),
        ("CONFLICT", lambda: commands.update(ref, 3, UpdateConfig(title="old"))),
    ]:
        with pytest.raises(SubjectError) as exc:
            operation()
        assert exc.value.code == code


@pytest.mark.parametrize(
    "action,arguments",
    [
        ("template_create", {"request_id": "id", "config": {**BODY, "path_request": None}}),
        (
            "template_create",
            {"request_id": "id", "config": {**BODY, "metadata": {**BODY["metadata"], "extra": 1}}},
        ),
        (
            "template_create",
            {"request_id": "id", "config": {**BODY, "context_policy": {"max_iterations": True}}},
        ),
        (
            "template_create",
            {
                "request_id": "id",
                "config": {**BODY, "model": {"model_overrides": {"x": float("nan")}}},
            },
        ),
        ("template_create", {"request_id": "id", "config": BODY, "principal": "forged"}),
        (
            "template_update",
            {"template_id": "a" * 32, "expected_revision": 1, "config": {"name": "renamed"}},
        ),
        ("template_archive", {"template_id": "a" * 32, "expected_revision": True}),
    ],
)
async def test_malformed_write_never_calls_commands(action, arguments):
    commands = Mock()
    dispatcher = Dispatcher(
        {
            TemplateFacade: TemplateFacade(None, None, commands),
            ProjectAgentFacade: None,
            RoomDirectoryFacade: None,
            RoomMemberFacade: None,
            RoomAttachmentFacade: None,
            RoomHistoryFacade: None,
            RoomChatFacade: None,
        }
    )
    with pytest.raises(SubjectError) as exc:
        await dispatcher.invoke(CTX, action, arguments)
    assert exc.value.code == "INVALID_ARGUMENT" and not commands.mock_calls


async def test_schema_and_provider_effects_match_first_write_and_repeat(tmp_path):
    with open_database(tmp_path / "subject.db") as db:
        dispatcher = compose_templates(
            db, None, database=None, agentconf=None, formats=None, abilities=None
        )

        async def invoke(action, body, changed):
            result = await invoke_template(dispatcher, CTX, action, body)
            assert result.reported_effect == ("EFFECT_OCCURRED" if changed else "NO_EFFECT")
            path = (
                Path(__file__).resolve().parents[2]
                / "protocol/subject/agent-templates"
                / f"{action}.yaml"
            )
            spec = yaml.safe_load(path.read_text())
            for key, value in (("input", body), ("output", result.value)):
                Draft202012Validator(spec[key]).validate(value)
            return result.value

        create = {
            "request_id": "id",
            "config": {
                **BODY,
                "prompt": {"system_prompt": "原文"},
                "model": {"model_overrides": {"custom": [1, True]}},
                "context_policy": {"window": {"size": 256}},
                "path_request": [
                    {
                        "scope": "agent",
                        "subpath": "notes",
                        "workspace_role": "main",
                        "access": "read",
                        "deny": False,
                    }
                ],
            },
        }
        first = await invoke("template_create", create, True)
        ref = {"template_id": first["template_id"], "expected_revision": 1}
        for patch in (
            {},
            {"title": None},
            {"tags": ["  "]},
            {"path_request": [{**first["path_request"][0], "subpath": "../secret"}]},
        ):
            with pytest.raises(SubjectError) as exc:
                await dispatcher.invoke(CTX, "template_update", {**ref, "config": patch})
            assert exc.value.code == "INVALID_ARGUMENT"
        second = await invoke(
            "template_update",
            {**ref, "config": {"path_request": [], "model": {}, "prompt": None}},
            True,
        )
        assert second["revision"] == 2 and second["path_request"] == []
        assert second["model"]["model_overrides"] is None
        assert (
            second["prompt"] == first["prompt"]
            and second["context_policy"] == first["context_policy"]
        )
        archive = {**ref, "expected_revision": 2}
        saved = await invoke("template_archive", archive, True)
        before = db.total_changes
        assert await invoke("template_archive", archive, False) == saved
        assert await invoke("template_create", create, False) == first
        assert db.total_changes == before
