"""同一批查询同时覆盖不可变快照替身和主库只读端口。"""

import sqlite3
from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path

import pytest
import yaml
from ghrah_subject.adapters.persistence.template_reader import SQLiteTemplateReader
from ghrah_subject.bootstrap.provider_host import invoke_template
from ghrah_subject.entity.common import CallContext, SubjectError
from ghrah_subject.entity.persistence import SummaryPage, TemplateFilter
from ghrah_subject.entity.template_config import MemberSnapshot, TemplateDetail
from ghrah_subject.routing.dispatch import Dispatcher
from ghrah_subject.routing.facades.project_agents import ProjectAgentFacade
from ghrah_subject.routing.facades.room_attachments import RoomAttachmentFacade
from ghrah_subject.routing.facades.room_chat import RoomChatFacade
from ghrah_subject.routing.facades.room_directory import RoomDirectoryFacade
from ghrah_subject.routing.facades.room_history import RoomHistoryFacade
from ghrah_subject.routing.facades.room_members import RoomMemberFacade
from ghrah_subject.routing.facades.templates import TemplateFacade
from ghrah_subject.serialization import encode
from ghrah_subject.service.templates.queries import TemplateQueries
from ghrah_subject.storage import open_database
from jsonschema import Draft202012Validator
from template_fixture import TemplateFixture

CTX = CallContext("reader", "agent-templates", "read", None)
CONFIG = {
    "metadata": {"namespace": "test", "name": "writer", "tags": ["one"]},
    "prompt": {"system_prompt": "private prompt"},
    "model": {"model_overrides": {"nested": [{"x": True}]}},
    "context_policy": {"window": {"extra": {"items": [1, 2]}}},
    "available_members": [
        {
            "namespace": "test",
            "name": "report",
            "member": "test.report.run",
            "type": "operation",
            "version": "1.0.0",
            "ability_type": "external",
        }
    ],
}


@dataclass(frozen=True)
class SnapshotReader:
    history: SummaryPage
    details: tuple[TemplateDetail, ...]
    snapshots: tuple[MemberSnapshot, ...]

    def page(self, filters: TemplateFilter) -> SummaryPage:
        assert filters.query in ("", "writer")
        if filters.include_history:
            assert filters.include_archived and filters.template_id == self.details[0].template_id
            return self.history
        return SummaryPage(self.history.items[:1], None)

    def detail(self, template_id, revision):
        return next(
            (
                d
                for d in self.details
                if d.template_id == template_id
                and (d.is_latest if revision is None else d.revision == revision)
            ),
            None,
        )

    def members(self, template_id, revision):
        return next(
            (
                m
                for m in self.snapshots
                if m.template_id == template_id
                and (m.is_latest if revision is None else m.revision == revision)
            ),
            None,
        )


def _seed(db):
    writer = TemplateFixture(db)
    ref = writer.create("reader", request_id="seed", config=CONFIG).value["template_id"]
    writer.update(
        template_id=ref, expected_revision=1, config={"title": "new", "available_members": []}
    )
    db.execute("ALTER TABLE agent_templates ADD COLUMN private TEXT DEFAULT 'hidden'")
    db.execute("PRAGMA query_only=ON")
    return ref


@pytest.fixture(params=["memory", "sqlite"])
def queries(tmp_path, request):
    with open_database(tmp_path / "project.sqlite3") as db:
        ref = _seed(db)
        reader = SQLiteTemplateReader(db)
        if request.param == "sqlite":
            before = db.total_changes
            yield ref, TemplateQueries(reader)
            assert db.total_changes == before
            return
        snapshot = SnapshotReader(
            reader.page(
                TemplateFilter(include_history=True, include_archived=True, template_id=ref)
            ),
            tuple(reader.detail(ref, n) for n in (1, 2)),
            tuple(reader.members(ref, n) for n in (1, 2)),
        )
    # 替身执行查询时数据库已关闭。
    yield ref, TemplateQueries(snapshot)


async def test_queries_preserve_exact_revision_and_public_contract(queries):
    ref, service = queries
    dispatcher = Dispatcher(
        {
            TemplateFacade: TemplateFacade(service, None, None),
            ProjectAgentFacade: None,
            RoomDirectoryFacade: None,
            RoomMemberFacade: None,
            RoomAttachmentFacade: None,
            RoomHistoryFacade: None,
            RoomChatFacade: None,
        }
    )
    old = {"template_id": ref, "revision": 1}
    results = {}
    for action, body in (
        ("template_list", {"query": " WRITER "}),
        ("template_revisions", {"template_id": ref}),
        ("template_get", old),
        ("template_members", old),
    ):
        first = await invoke_template(dispatcher, CTX, action, body)
        assert first.reported_effect == "NO_EFFECT"
        assert encode(await dispatcher.invoke(CTX, action, body)) == first.value
        path = Path(__file__).resolve().parents[2] / "protocol/subject/project" / f"{action}.yaml"
        spec = yaml.safe_load(path.read_text())
        Draft202012Validator(spec["input"]).validate(body)
        Draft202012Validator(spec["output"]).validate(first.value)
        results[action] = first.value
    assert [v["revision"] for v in results["template_list"]["items"]] == [2]
    assert [v["revision"] for v in results["template_revisions"]["items"]] == [2, 1]
    detail = results["template_get"]
    assert detail["model"]["model_overrides"] == CONFIG["model"]["model_overrides"]
    assert detail["context_policy"]["window"] == CONFIG["context_policy"]["window"]
    assert detail["prompt"] == CONFIG["prompt"]
    assert results["template_members"] == {
        **old,
        "is_latest": False,
        "available_members": CONFIG["available_members"],
    }
    assert service.members(ref, None).available_members == ()
    assert service.get(ref, None).metadata.title == "new"
    for action in ("template_get", "template_members"):
        with pytest.raises(SubjectError) as exc:
            await dispatcher.invoke(CTX, action, {**old, "revision": 99})
        assert exc.value.code == "NOT_FOUND"
    detail["model"]["model_overrides"]["nested"].clear()
    assert (
        encode(await dispatcher.invoke(CTX, "template_get", old))["model"]["model_overrides"]
        == CONFIG["model"]["model_overrides"]
    )
    item = service.get(ref, 1)
    assert isinstance(item.available_members, tuple) and item.metadata.tags == ("one",)
    with pytest.raises(FrozenInstanceError):
        item.available_members[0].version = "changed"


def test_members_do_not_even_read_prompt_or_other_private_columns(tmp_path):
    with open_database(tmp_path / "subject.db") as db:
        ref = _seed(db)
        columns = set()

        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == "agent_templates":
                columns.add(column)
            return sqlite3.SQLITE_OK

        db.set_authorizer(authorize)
        before = db.total_changes
        reader = SQLiteTemplateReader(db)
        for _ in range(2):
            assert reader.members(ref, 1).available_members
            assert db.total_changes == before
        assert "available_members" in columns
        assert columns <= {
            "template_id",
            "revision",
            "format",
            "metadata",
            "is_latest",
            "available_members",
        }
