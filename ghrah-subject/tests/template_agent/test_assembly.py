"""纯装配按精确快照比较两种引用，禁止绑定和额外授权。"""

from dataclasses import replace

import pytest
from ghrah_subject.adapters.persistence.template_reader import SQLiteTemplateReader
from ghrah_subject.entity import ProjectAgentCreateInputDTO
from ghrah_subject.entity.common import SubjectError
from ghrah_subject.routing.template_models import decode
from ghrah_subject.serialization import encode
from ghrah_subject.service.project_agents.assembly import assemble


def test_visible_pool_selection_and_order(creation):
    db, request = creation
    snapshot = SQLiteTemplateReader(db).detail(request.template_id, 1)
    body, payload = assemble(request, snapshot, "stable")
    assert payload.system_prompt == "历史修订\n"
    assert payload.abilities == payload.visible_abilities == body.abilities
    assert [ref.kind for ref in body.abilities] == ["mcp", "operation", "skill"]
    assert "initial_bindings" not in encode(payload)
    for choices in [
        None,
        list(reversed(encode(snapshot)["available_members"])),
        encode(payload)["abilities"],
    ]:
        dto = decode(ProjectAgentCreateInputDTO, {**encode(request), "abilities": choices})
        assert assemble(dto, snapshot, "stable") == (body, payload)
    _, empty = assemble(replace(request, abilities=()), snapshot, "stable")
    assert not empty.abilities and empty.visible_abilities == payload.abilities
    with pytest.raises(SubjectError):
        assemble(replace(request, template_revision=2), snapshot, "stable")


@pytest.mark.parametrize(
    "change",
    [
        {"version": "2.0.0"},
        {"version": None},
        {"ability_type": "kernel"},
        {"type": "operation"},
        {"member": "test.other.skill"},
        {"default_binding": "alias"},
        {"namespace": "unknown"},
        {"extra": True},
        {"name": False},
        {},
    ],
)
def test_bad_reference_or_duplicate_never_accepted(creation, change):
    db, request = creation
    snapshot = SQLiteTemplateReader(db).detail(request.template_id, 1)
    member = encode(snapshot.available_members[0])
    items = [{**member, **change}] if change else [member, member]
    with pytest.raises(SubjectError):
        dto = decode(ProjectAgentCreateInputDTO, {**encode(request), "abilities": items})
        assemble(dto, snapshot, "stable")
