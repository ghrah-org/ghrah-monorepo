"""分派、入口和随安装包提供的公开声明。"""

import runpy
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from ghrah_subject.bootstrap.declarations import (
    LARGE_PAYLOADS,
    ROOM_PAYLOADS,
    SCHEMES,
    TEMPLATE_PAYLOADS,
)
from ghrah_subject.bootstrap.provider_host import template_context
from ghrah_subject.bootstrap.validation import (
    browser_templates,
    legacy_actions,
    load_contract,
    validate_contract,
)
from ghrah_subject.entity.common import CallContext, SubjectError
from ghrah_subject.entity.template_config import TemplateDetail, TemplateWrite
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.routing.actions import Action
from ghrah_subject.routing.dispatch import Dispatcher, index_routes
from ghrah_subject.routing.facades.project_agents import ProjectAgentFacade
from ghrah_subject.routing.facades.room_attachments import RoomAttachmentFacade
from ghrah_subject.routing.facades.room_chat import RoomChatFacade
from ghrah_subject.routing.facades.room_directory import RoomDirectoryFacade
from ghrah_subject.routing.facades.room_history import RoomHistoryFacade
from ghrah_subject.routing.facades.room_members import RoomMemberFacade
from ghrah_subject.routing.facades.templates import TemplateFacade
from ghrah_subject.routing.routes import ROUTES
from ghrah_subject.storage import open_database
from ghrah_subject.template_protocol import ACTIONS as TEMPLATE_ACTIONS
from jsonschema import Draft202012Validator

PACKAGE = Path(__file__).resolve().parents[2]
CTX = CallContext("observer", "/browser", "call", None)
REF = {"template_id": "a" * 32}


def test_index_is_exhaustive_unique_and_read_only():
    index = index_routes(ROUTES)
    assert set(index) == set(Action) and len(index) == 30
    assert len({route.handler for route in ROUTES}) == 30
    assert len({dto for route in ROUTES for dto in (route.input, route.output)}) == 60
    with pytest.raises(TypeError):
        index["template_get"] = ROUTES[0]
    first, other = ROUTES[:2]
    for invalid in (
        ROUTES[1:],
        (*ROUTES, first),
        (replace(first, handler=other.handler), *ROUTES[1:]),
        (replace(first, input=other.input), *ROUTES[1:]),
        (replace(first, output=other.output), *ROUTES[1:]),
        (replace(first, output=dict), *ROUTES[1:]),
        (replace(first, handler=TemplateFacade), *ROUTES[1:]),
    ):
        with pytest.raises(ValueError, match=first.action):
            index_routes(invalid)


def test_packaged_contract_covers_old_and_new_handlers_without_overlap(tmp_path):
    contract = load_contract()
    assert contract == runpy.run_path(str(PACKAGE / "tools/template_contract.py"))["contract"]()
    with open_database(tmp_path / "subject.db") as db:
        project = ProjectProtocol(db, data_dir=tmp_path)
        try:
            with pytest.raises(SubjectError, match="许可"):
                project.open("/browser", ["project_agent_create"])
            legacy = legacy_actions(project.legacy_actions, agent_enabled=False)
        finally:
            project.appearance.close()
            project.attachments.close()
    actions = index_routes(ROUTES).keys()
    assert len(legacy) == 68

    def check(old=legacy, payloads=TEMPLATE_PAYLOADS):
        validate_contract(contract, SCHEMES, actions, old, payloads, LARGE_PAYLOADS)

    check()
    for name in ROOM_PAYLOADS:
        with pytest.raises(ValueError, match="重复声明.*" + name):
            validate_contract(
                contract,
                SCHEMES,
                actions,
                legacy,
                TEMPLATE_PAYLOADS,
                {**LARGE_PAYLOADS, name: ["result"]},
            )
    ordered = contract["schemes"]["agent-templates"]["actions"]
    ordered.reverse()
    with pytest.raises(ValueError, match="agent-templates.*顺序"):
        check()
    ordered.reverse()
    with pytest.raises(ValueError, match="template_list"):
        check([*legacy, "template_list"])
    with pytest.raises(ValueError, match="project_agent_create"):
        check([*legacy, "project_agent_create"])
    with pytest.raises(ValueError, match="project_agent_create"):
        validate_contract(contract, SCHEMES, actions, legacy, TEMPLATE_PAYLOADS, {})
    for action in TEMPLATE_PAYLOADS:
        with pytest.raises(ValueError, match=action):
            check(payloads={**TEMPLATE_PAYLOADS, action: []})
    creation = contract["routes"]["project-agent-create"]
    creation["path"] = "/wrong"
    with pytest.raises(ValueError, match="project_agent_create"):
        check()
    creation["path"] = "/api/subject/project/project-agent-create"
    contract["routes"]["template-get"]["path"] = "/wrong"
    with pytest.raises(ValueError, match="template_get"):
        check()


def test_managed_publication_checks_resource_grants_and_feature_switch():
    config = {"template_management": True}
    allowed = ["template_get", "template_list"]
    assert browser_templates(config, allowed) == ("template_list", "template_get")
    assert browser_templates({}, allowed) == ()
    assert browser_templates({**config, "observer_publication": None}, allowed) == ()
    route = load_contract()["routes"]["template-get"]
    descriptor = {"target": "/scheme/project/default/browser", "routes": [route]}
    config["observer_publication"] = {"descriptor": descriptor}
    assert browser_templates(config, allowed) == ("template_get",)
    with pytest.raises(ValueError, match="template_get"):
        browser_templates(config, [])
    with pytest.raises(ValueError, match="template_get"):
        browser_templates({**config, "template_management": False}, allowed)
    descriptor["target"] = "/scheme/agent-template/default"
    with pytest.raises(ValueError, match="template_get"):
        browser_templates(config, allowed)


def test_protocol_exposes_flat_public_shapes_from_same_routes():
    handlers = runpy.run_path(str(PACKAGE / "tools/template_handlers.py"))["handlers"]()
    for name, route in index_routes(ROUTES).items():
        if name not in TEMPLATE_ACTIONS:
            assert name not in handlers
            continue
        spec = handlers[name]
        assert spec["handler"] is route.handler
        command = issubclass(route.output, TemplateWrite)
        assert spec["kind"] == ("command" if command else "query")
        output = TemplateDetail if command else route.output
        for direction, model in [("input", route.input), ("output", output)]:
            schema = spec[direction]
            Draft202012Validator.check_schema(schema)
            assert set(schema["properties"]) == {field.name for field in fields(model)}
            for obj in [schema, *schema.get("$defs", {}).values()]:
                assert not set(obj.get("properties", {})) & {
                    "principal",
                    "ctx",
                    "request",
                    "dto",
                    "encoded",
                    "reported_effect",
                    "changed",
                    "deadline",
                }
                if "properties" in obj:
                    assert obj["additionalProperties"] is False
            for scheme in ["project", "agent-templates"]:
                path = PACKAGE / "protocol/subject" / scheme / f"{name}.yaml"
                assert yaml.safe_load(path.read_text())[direction] == schema
        Draft202012Validator(spec["input"]).validate(spec["example"])


@pytest.mark.parametrize(
    ("scheme", "resource", "principal", "allowed", "published"),
    [
        ("project", "/browser", "impostor", True, True),
        ("project", "/browser", "observer", True, False),
        ("project", "/projects/other", "observer", True, True),
        ("project", "agent-templates", "observer", True, True),
        ("agent-templates", "/browser", "observer", True, True),
        ("agent-templates", "agent-templates", "reader", False, True),
    ],
)
def test_reject_wrong_principal_resource_and_permissions(
    scheme, resource, principal, allowed, published
):
    context = SimpleNamespace(provider_object_id=resource, principal=principal)
    with pytest.raises(SubjectError) as exc:
        template_context(
            context,
            scheme,
            "template_get",
            ["template_get"] if allowed else [],
            "observer",
            ("template_get",) if published else (),
        )
    assert exc.value.code == "ACCESS_DENIED"


@pytest.mark.parametrize(
    ("action", "body"),
    [
        ("template_list", {"cursor": {**REF, "revision": 1, "extra": True}}),
        ("template_list", {"include_archived": 1}),
        ("template_revisions", {**REF, "cursor": {**REF, "revision": True}}),
        ("template_get", {**REF, "revision": True}),
        ("template_members", {**REF, "revision": "1"}),
        ("template_get", {**REF, "project_id": "b" * 32}),
        ("template_member_options", {"deadline": 123}),
        ("template_endpoints", {"principal": "root"}),
        ("template_create", {}),
    ],
)
async def test_invalid_input_never_reaches_business_service(action, body):
    queries, catalog = Mock(), Mock()
    dispatcher = Dispatcher(
        {
            TemplateFacade: TemplateFacade(queries, catalog, Mock()),
            ProjectAgentFacade: None,
            RoomDirectoryFacade: None,
            RoomMemberFacade: None,
            RoomAttachmentFacade: None,
            RoomHistoryFacade: None,
            RoomChatFacade: None,
        }
    )
    with pytest.raises(SubjectError) as exc:
        await dispatcher.invoke(CTX, action, body)
    assert exc.value.code == "INVALID_ARGUMENT"
    assert queries.mock_calls == catalog.mock_calls == []


def test_creation_publication_requires_control_even_with_valid_grant():
    route = load_contract()["routes"]["project-agent-create"]
    descriptor = {"target": "/scheme/project/default/browser", "routes": [route]}
    config = {"observer_publication": {"descriptor": descriptor}}
    with pytest.raises(ValueError, match="project_agent_create"):
        browser_templates(config, [route["action"]])
    config["agent_control"] = {"path": "unused", "token": "unused"}
    assert browser_templates(config, [route["action"]]) == ()
    with pytest.raises(ValueError, match="project_agent_create"):
        browser_templates(config, [])
    descriptor["routes"].append(route)
    with pytest.raises(ValueError, match="project_agent_create"):
        browser_templates(config, [route["action"]])


def test_project_creation_export_matches_route_and_public_relation(monkeypatch):
    monkeypatch.syspath_prepend(str(PACKAGE / "tools"))
    spec = runpy.run_path(str(PACKAGE / "tools/project_handlers.py"))["handlers"]()[
        "project_agent_create"
    ]
    route = index_routes(ROUTES)[Action.PROJECT_AGENT_CREATE]
    assert spec["handler"] is route.handler
    path = PACKAGE / "protocol/subject/project/project_agent_create.yaml"
    public = yaml.safe_load(path.read_text())
    for key in ("input", "output"):
        assert spec[key] == public[key]
        Draft202012Validator.check_schema(spec[key])
        assert (
            not {"principal", "ctx", "changed", "core_request_id", "payload"}
            & spec[key]["properties"].keys()
        )
    Draft202012Validator(spec["input"]).validate(spec["example"])
    response = {
        **spec["example"],
        "description": "",
        "agent_id": "c" * 32,
        "revision": 0,
        "archived": False,
    }
    del response["request_id"]
    for extra in ({}, {"deletion_state": "deleting"}, {"deletion_state": "deleted"}):
        Draft202012Validator(spec["output"]).validate({**response, **extra})


@pytest.mark.parametrize("swap", [False, True], ids=["reuse", "swap"])
def test_canonical_table_cannot_redirect_detail_to_members(monkeypatch, swap):
    """同时改错默认表的输入、输出和门面，不能靠与默认表自身对比通过。"""
    from ghrah_subject.routing import routes

    original = {r.action: r for r in ROUTES}
    substitutions = {Action.GET: Action.MEMBERS}
    if swap:
        substitutions[Action.MEMBERS] = Action.GET
    changed = tuple(
        replace(original[substitutions[r.action]], action=r.action)
        if r.action in substitutions
        else r
        for r in ROUTES
    )
    monkeypatch.setattr(routes, "ROUTES", changed)
    with pytest.raises(ValueError, match="template_get"):
        Dispatcher(
            {
                TemplateFacade: None,
                ProjectAgentFacade: None,
                RoomDirectoryFacade: None,
                RoomMemberFacade: None,
                RoomAttachmentFacade: None,
                RoomHistoryFacade: None,
                RoomChatFacade: None,
            }
        )


def test_project_payload_cannot_override_template_result(tmp_path):
    with open_database(tmp_path / "subject.db") as db:
        project = ProjectProtocol(db, data_dir=tmp_path)
        try:
            legacy = legacy_actions(project.legacy_actions, False)
        finally:
            project.appearance.close()
            project.attachments.close()
    with pytest.raises(ValueError, match="template_archive"):
        validate_contract(
            load_contract(),
            SCHEMES,
            index_routes(ROUTES).keys(),
            legacy,
            TEMPLATE_PAYLOADS,
            {**LARGE_PAYLOADS, "template_archive": ["request"]},
        )


def test_agent_management_must_have_explicit_creation_binding(tmp_path):
    with open_database(tmp_path / "subject.db") as db:
        with pytest.raises(ValueError, match="project_agent_create"):
            ProjectProtocol(
                db, data_dir=tmp_path, agent_management=(None, "core", {"path": "", "token": ""})
            )


@pytest.mark.parametrize("scheme", ["project", "agent-templates"])
def test_each_effective_scheme_has_the_right_direction(scheme):
    from ghrah_subject.bootstrap.validation import validate_payloads

    effective = {
        "project": {**TEMPLATE_PAYLOADS, **LARGE_PAYLOADS, **ROOM_PAYLOADS},
        "agent-templates": dict(TEMPLATE_PAYLOADS),
    }
    declared = load_contract()["schemes"]
    validate_payloads(effective, declared)
    effective[scheme]["template_archive"] = ["request"]
    with pytest.raises(ValueError, match=scheme + " template_archive"):
        validate_payloads(effective, declared)


def test_duplicate_bindings_report_both_sources_before_merging():
    from ghrah_subject.legacy_handlers import unique_handlers

    entries = [("room_list", Mock())]
    with pytest.raises(ValueError, match="room_list.*Rooms.*Projects"):
        unique_handlers(("Rooms", entries), ("Projects", entries))
    with pytest.raises(ValueError, match="room_list.*Rooms.*Rooms"):
        unique_handlers(("Rooms", entries + entries))


async def test_third_facade_needs_no_dispatcher_branch(monkeypatch):
    from ghrah_subject.entity.template_dto import TemplateListInputDTO, TemplateListOutputDTO
    from ghrah_subject.routing import routes
    from ghrah_subject.routing.actions import implements

    class Listing:
        @implements(Action.LIST)
        async def list(
            self, ctx: CallContext, request: TemplateListInputDTO
        ) -> TemplateListOutputDTO:
            assert ctx is CTX and request.query == "one"
            return TemplateListOutputDTO((), None)

    rows = tuple(
        replace(row, facade=Listing, handler=Listing.list) if row.action == Action.LIST else row
        for row in ROUTES
    )
    monkeypatch.setattr(routes, "ROUTES", rows)
    bindings = {
        TemplateFacade: None,
        ProjectAgentFacade: None,
        RoomDirectoryFacade: None,
        RoomMemberFacade: None,
        RoomAttachmentFacade: None,
        RoomHistoryFacade: None,
        RoomChatFacade: None,
    }
    with pytest.raises(ValueError, match="template_list"):
        Dispatcher(bindings)
    with pytest.raises(ValueError, match="template_list"):
        Dispatcher({**bindings, Listing: object()})
    dispatcher = Dispatcher({**bindings, Listing: Listing()})
    assert await dispatcher.invoke(CTX, "template_list", {"query": "one"}) == TemplateListOutputDTO(
        (), None
    )
    with pytest.raises(SubjectError) as denied:
        await dispatcher.invoke(CTX, "template_get", REF)
    assert denied.value.code == "ACCESS_DENIED"


def test_member_commands_each_require_their_own_facade_binding():
    members = [route for route in ROUTES if route.facade is RoomMemberFacade]
    assert len(members) == 4
    for route in members:
        with pytest.raises(ValueError, match=route.action):
            index_routes(tuple(item for item in ROUTES if item is not route))


def test_missing_or_explicitly_disabled_creation_cannot_enable_agent_management(tmp_path):
    with pytest.raises(ValueError, match="project_agent_create"):
        Dispatcher({TemplateFacade: None})
    dispatcher = Dispatcher(
        {
            TemplateFacade: None,
            ProjectAgentFacade: None,
            RoomDirectoryFacade: None,
            RoomMemberFacade: None,
            RoomAttachmentFacade: None,
            RoomHistoryFacade: None,
            RoomChatFacade: None,
        }
    )
    with open_database(tmp_path / "subject.db") as db:
        with pytest.raises(ValueError, match="project_agent_create"):
            ProjectProtocol(
                db,
                data_dir=tmp_path,
                dispatcher=dispatcher,
                agent_management=(None, "core", {"path": "", "token": ""}),
            )


def test_only_template_configuration_writes_use_compatibility_decoder():
    from ghrah_subject.routing.template_models import decode
    from ghrah_subject.serialization import strict_decode

    assert len(TEMPLATE_ACTIONS) == 9
    for route in ROUTES:
        expected = decode if route.action in (Action.CREATE, Action.UPDATE) else strict_decode
        assert route.decoder is expected


@pytest.mark.parametrize("action", ["room_chat_send", "room_human_input_respond"])
def test_room_payload_directions_cannot_disappear_or_leak_to_other_schemes(action):
    from ghrah_subject.bootstrap.validation import validate_payloads

    declared = load_contract()["schemes"]
    for scheme, name, directions in (
        ("project", action, None),
        ("project", action, ["result"]),
        ("project", "room_get", ["request"]),
        ("agent-templates", action, ["request"]),
        ("lifecycle", action, ["request"]),
    ):
        effective = {
            "project": {**TEMPLATE_PAYLOADS, **LARGE_PAYLOADS, **ROOM_PAYLOADS},
            "agent-templates": dict(TEMPLATE_PAYLOADS),
        }
        if directions is None:
            effective[scheme].pop(name)
        else:
            effective.setdefault(scheme, {})[name] = directions
        with pytest.raises(ValueError, match=f"{scheme} {name}"):
            validate_payloads(effective, declared)
