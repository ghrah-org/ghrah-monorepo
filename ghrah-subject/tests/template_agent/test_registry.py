"""不依赖真实 Core 的创建决策。内存和 SQLite 使用相同的服务与行为断言。"""

from contextlib import contextmanager
from dataclasses import replace

import pytest
from ghrah_subject.bootstrap.composition import creation_registry
from ghrah_subject.entity.common import SubjectError
from ghrah_subject.entity.creation import CoreReceipt, CreationState, StoredIntent
from ghrah_subject.entity.project_agents import ProjectAgent, ProjectAgentCreateInputDTO
from ghrah_subject.entity.template_config import CreateConfig, Metadata
from ghrah_subject.projects import Projects
from ghrah_subject.service.project_agents.registry import CreationRegistry
from ghrah_subject.service.templates.rules import initial
from template_fixture import TemplateFixture


class MemoryStore:
    """仅记录事实，不在替身里重写受理、归档或登记规则。"""

    def __init__(self):
        self.snapshot = initial(CreateConfig(Metadata("test", "writer")), "a" * 32, "now")
        self.archived = False
        self.rows = {}
        self.agents = {}
        self.writing = False

    @contextmanager
    def transaction(self):
        assert not self.writing
        self.writing = True
        rows, agents = self.rows.copy(), self.agents.copy()
        try:
            yield
        except BaseException:
            self.rows, self.agents = rows, agents
            raise
        finally:
            self.writing = False

    def find(self, principal, request_id):
        assert self.writing
        return self.rows.get((principal, request_id))

    def project_archived(self, project_id):
        assert self.writing
        return self.archived

    def template(self, template_id, revision):
        assert self.writing
        if (template_id, revision) == (self.snapshot.template_id, self.snapshot.revision):
            return self.snapshot

    def insert(self, intent):
        assert self.writing
        key = intent.principal, intent.request_id
        assert key not in self.rows
        self.rows[key] = StoredIntent(intent, None, True)

    def state(self, intent):
        row = self.rows.get((intent.principal, intent.request_id))
        if row:
            return CreationState(
                row.intent, row.agent_id, self.archived, self.snapshot.archived_at is not None
            )

    def occupied(self, agent_id):
        assert self.writing
        return agent_id in self.agents

    def relation(self, agent_id):
        assert self.writing
        return self.agents.get(agent_id)

    def attach(self, intent, agent_id):
        assert self.writing
        key = intent.principal, intent.request_id
        self.rows[key] = replace(self.rows[key], agent_id=agent_id)
        body = intent.identity
        self.agents[agent_id] = ProjectAgent(
            agent_id,
            body.project_id,
            body.template_id,
            body.template_revision,
            body.name,
            body.description,
            0,
            False,
        )


@pytest.fixture(params=["memory", "sqlite"])
def registry_case(request):
    if request.param == "memory":
        store = MemoryStore()
        ids = iter(["e" * 32, "f" * 32])
        service = CreationRegistry(store, lambda: next(ids))
        item = ProjectAgentCreateInputDTO("a", "b" * 32, "a" * 32, 1, "作者")

        def archive(target):
            if target == "project":
                store.archived = True
            else:
                store.snapshot = replace(store.snapshot, archived_at="now")
    else:
        db, item = request.getfixturevalue("creation")
        service = creation_registry(db)

        def archive(target):
            if target == "project":
                Projects(db).handlers()["project_archive"](
                    project_id=item.project_id, expected_revision=0
                )
            else:
                TemplateFixture(db).archive(template_id=item.template_id, expected_revision=2)

    return service, item, archive


@pytest.mark.parametrize("target", ["project", "template"])
def test_archive_stops_new_dispatch_but_allows_confirmation(registry_case, target):
    service, request, archive = registry_case
    with pytest.raises(SubjectError) as paused:
        service.accept("owner", request, allow_new=False)
    assert paused.value.code == "CREATION_PAUSED"
    initial = service.accept("owner", request)
    assert initial.created
    service.check_dispatch(initial.intent)
    archive(target)
    with pytest.raises(SubjectError) as denied:
        service.accept("owner", replace(request, request_id="new"))
    assert denied.value.code == target.upper() + "_ARCHIVED"
    assert service.accept("owner", request, allow_new=False).intent == initial.intent
    with pytest.raises(SubjectError) as conflict:
        service.accept("owner", replace(request, name="改名"), allow_new=False)
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(SubjectError) as stopped:
        service.check_dispatch(initial.intent)
    assert stopped.value.code == "CREATION_PENDING"
    receipt = CoreReceipt(initial.intent.payload.request_id, "c" * 32, "NO_EFFECT")
    saved = service.register(initial.intent, receipt)
    assert saved.changed
    assert service.accept("owner", request, allow_new=False).relation == saved.value
    assert not service.register(initial.intent, receipt).changed


def test_registration_cannot_rebind_or_use_another_intent(registry_case):
    service, request, _ = registry_case
    first = service.accept("owner", request).intent
    other = service.accept("other", request).intent
    receipt = CoreReceipt(first.payload.request_id, "c" * 32, "EFFECT_OCCURRED")
    assert service.register(first, receipt).changed
    with pytest.raises(SubjectError):
        service.check_dispatch(first)
    for candidate, evidence in [
        (first, replace(receipt, agent_id="d" * 32)),
        (other, receipt),
        (other, replace(receipt, request_id=other.payload.request_id)),
    ]:
        with pytest.raises(SubjectError) as conflict:
            service.register(candidate, evidence)
        assert conflict.value.code == "CREATION_PENDING"
    assert service.accept("other", request).relation is None
    assert service.accept("owner", request).relation.agent_id == receipt.agent_id


async def test_agent_facade_without_control_cannot_accept_creation(creation, tmp_path):
    from contextlib import closing
    from unittest.mock import AsyncMock

    from ghrah_subject.bootstrap.composition import compose_templates
    from ghrah_subject.protocol import ProjectProtocol
    from ghrah_subject.routing.facades.project_agents import ProjectAgentFacade
    from ghrah_subject.serialization import encode

    db, request = creation
    service = AsyncMock()
    dispatcher = compose_templates(
        db,
        None,
        database=None,
        agentconf=None,
        formats=None,
        abilities=None,
        agents=ProjectAgentFacade(service),
    )
    action = "project_agent_create"
    assert dispatcher.enabled(action)
    project = ProjectProtocol(db, data_dir=tmp_path, dispatcher=dispatcher)
    with closing(project.appearance), closing(project.attachments):
        assert action not in project.actions
        assert project.open("/browser", ["room_list", action]) == ["room_list"]
        with pytest.raises(SubjectError) as exc:
            await project.invoke("/browser", None, action, encode(request))
        assert exc.value.code == "ACCESS_DENIED"
        service.create.assert_not_awaited()
        assert not db.in_transaction
