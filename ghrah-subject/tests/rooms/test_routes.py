"""用独立门面模拟迁移，核对分派、写入互斥和生产入口的拒绝边界。"""

import asyncio
import runpy
from contextlib import closing
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from unittest.mock import Mock

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_subject import protocol
from ghrah_subject.bootstrap.composition import compose_templates
from ghrah_subject.bootstrap.publication import check_profiles
from ghrah_subject.bootstrap.validation import load_contract
from ghrah_subject.entity.common import CallContext, CommandResult, SubjectError
from ghrah_subject.results import Write
from ghrah_subject.routing import dispatch, routes
from ghrah_subject.routing.actions import implements
from ghrah_subject.routing.facades.templates import TemplateFacade
from ghrah_subject.routing.routes import RouteSpec
from ghrah_subject.storage import open_database

from . import host as harness
from .host import BROWSER
from .test_contract_samples import ALL, ATTACHMENTS, CHAT, UPLOAD

TOOLS = Path(__file__).resolve().parents[2] / "tools"


class ProbeAction(StrEnum):
    LIST = "room_list"
    ARCHIVE = "room_archive"


@dataclass(frozen=True)
class ListInput:
    project_id: str


@dataclass(frozen=True)
class ListOutput:
    project_id: str


@dataclass(frozen=True)
class ArchiveInput:
    project_id: str
    room_id: str
    expected_revision: int


@dataclass(frozen=True)
class Receipt:
    revision: int


@dataclass(frozen=True)
class ArchiveOutput(CommandResult):
    value: Receipt


class Probe:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.seen = []

    @implements(ProbeAction.LIST)
    async def rooms(self, ctx: CallContext, request: ListInput) -> ListOutput:
        self.seen.append((ctx, request))
        return ListOutput(request.project_id)

    @implements(ProbeAction.ARCHIVE)
    async def archive(self, ctx: CallContext, request: ArchiveInput) -> ArchiveOutput:
        self.seen.append((ctx, request))
        self.started.set()
        await self.release.wait()
        return ArchiveOutput(Receipt(request.expected_revision + 1), True)


PROBES = (
    RouteSpec(ProbeAction.LIST, ListInput, ListOutput, Probe, Probe.rooms),
    RouteSpec(ProbeAction.ARCHIVE, ArchiveInput, ArchiveOutput, Probe, Probe.archive),
)


@pytest.fixture
def simulated(monkeypatch, sample):
    monkeypatch.setattr(dispatch, "Action", ProbeAction)
    monkeypatch.setattr(routes, "ROUTES", PROBES)
    with open_database(sample.path) as db:

        def compose(domains):
            return compose_templates(
                db,
                Mock(),
                database=None,
                agentconf=None,
                formats=None,
                abilities=None,
                domains=domains,
            )

        yield db, compose


async def test_conflicting_and_disabled_routes_never_fall_back(monkeypatch, simulated, tmp_path):
    db, compose = simulated
    for domains, error in (
        ({}, "room_list"),
        ({Probe: object()}, "room_list"),
        ({TemplateFacade: None}, "重复装配"),
    ):
        with pytest.raises(ValueError, match=error):
            compose(domains)
    original = protocol.Projects.handlers
    with monkeypatch.context() as patch:
        patch.setattr(
            protocol.Projects, "handlers", lambda self: {**original(self), "room_archive": Mock()}
        )
        for instance in (None, Probe()):
            with pytest.raises(ValueError, match="新旧分派.*room_archive"):
                protocol.ProjectProtocol(
                    db, data_dir=tmp_path, dispatcher=compose({Probe: instance})
                )
    dispatcher = compose({Probe: None})
    project = protocol.ProjectProtocol(db, data_dir=tmp_path, dispatcher=dispatcher)
    with closing(project.attachments), closing(project.appearance):
        assert not dispatcher.enabled_actions
        assert not set(ProbeAction) & project.actions
        with pytest.raises(SubjectError, match="许可"):
            project.open("/browser", ["room_list"])
        with pytest.raises(SubjectError, match="不属于"):
            await project.invoke("/browser", BROWSER, "room_list", {})


async def test_scoped_dispatch_and_legacy_writes_share_admission(simulated, sample, tmp_path):
    db, compose = simulated
    probe = Probe()
    dispatcher = compose({Probe: probe})
    project = protocol.ProjectProtocol(db, data_dir=tmp_path, dispatcher=dispatcher)
    path = f"/projects/{sample.project}/rooms"
    room = f"{path}/{sample.room}"
    args = {"expected_revision": 0}
    with closing(project.attachments), closing(project.appearance):
        assert set(ProbeAction) <= project.actions
        assert not project.legacy_actions.intersection(ProbeAction)
        assert project.open(path, list(ProbeAction)) == ["room_list"]
        assert project.open(room, list(ProbeAction)) == ["room_archive"]
        for target, body, code in (
            (path, args, "ACCESS_DENIED"),
            (room + "/other", args, "NOT_FOUND"),
            (room.replace(sample.project, sample.foreign), args, "NOT_FOUND"),
            (room, {**args, "room_id": sample.other}, "INVALID_ARGUMENT"),
            (room, {**args, "principal": "forged"}, "INVALID_ARGUMENT"),
            (room, {"expected_revision": False}, "INVALID_ARGUMENT"),
        ):
            with pytest.raises(SubjectError) as exc:
                await project.invoke(target, BROWSER, "room_archive", body)
            assert exc.value.code == code
        assert not probe.seen
        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            write = tasks.create_task(project.invoke(room, BROWSER, "room_archive", args))
            await probe.started.wait()
            old = tasks.create_task(
                project.invoke(f"/projects/{sample.project}", BROWSER, "project_restore", args)
            )
            await asyncio.sleep(0)
            assert not old.done()
            assert await project.invoke(path, BROWSER, "room_list", {}) == {
                "project_id": sample.project
            }
            probe.release.set()
        assert write.result() == Write({"revision": 1}, True)
        assert not old.result().changed
        assert probe.seen == [
            (
                CallContext(BROWSER.principal, room, None, None),
                ArchiveInput(**sample.scope, **args),
            ),
            (CallContext(BROWSER.principal, path, None, None), ListInput(sample.project)),
        ]


def test_project_export_includes_only_migrated_room_dtos(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    import room_handlers
    import template_handlers

    project = runpy.run_path(str(TOOLS / "project_handlers.py"))["handlers"]
    reads = {"room_list", "room_get", "room_member_list", "room_attachment_read", "room_chat_read"}
    names = reads | {
        "room_chat_send",
        "room_human_input_respond",
        "room_chat_archive_history",
        "room_create",
        "room_update",
        "room_archive",
        "room_restore",
        "room_member_add",
        "room_member_remove",
        "room_member_set_default_branch",
        *ATTACHMENTS,
        *UPLOAD.values(),
    }
    assert room_handlers.handlers().keys() == names
    exported = project()
    assert len(exported) == 36
    assert len(template_handlers.handlers()) == 9
    assert not names.intersection(template_handlers.handlers())
    index = dispatch.index_routes(routes.ROUTES)
    for name in names:
        spec = exported[name]
        assert spec["kind"] == ("query" if name in reads else "command")
        assert spec["handler"] is index[name].handler
        assert spec["input"]["additionalProperties"] is False
        assert spec["input"]["properties"].keys() == index[name].input.__dataclass_fields__.keys()
    monkeypatch.setitem(project.__globals__, "room_handlers", lambda: {"project_agent_create": {}})
    with pytest.raises(ValueError, match="project_agent_create"):
        project()


@pytest.mark.parametrize(
    "change", ["target", "missing", "path", "duplicate", "quota", "upload", "extra"]
)
async def test_managed_mismatch_stops_before_serving(host, monkeypatch, change):
    original = harness._managed_publication

    def broken(distribution):
        publication = original(distribution)
        descriptor = publication["descriptor"]
        items = descriptor["routes"]
        by_name = {r["action"]: r for r in items}
        if change == "target":
            descriptor["target"] = "/scheme/project/default/"
        elif change == "missing":
            items.remove(by_name["room_member_add"])
        elif change == "path":
            by_name["room_get"]["path"] = "/api/other"
        elif change == "duplicate":
            items.append(by_name["room_list"])
        elif change == "quota":
            by_name["room_chat_send"]["request_body_bytes"] = "rpc"
        elif change == "upload":
            upload = by_name["room_attachment_begin"]["upload"]
            upload["append"], upload["finish"] = upload["finish"], upload["append"]
        else:
            items.append({"action": "room_attachment_finish", "path": "/extra", "method": "POST"})
        return publication

    monkeypatch.setattr(harness, "_managed_publication", broken)
    with pytest.RaisesGroup(pytest.RaisesExc(ValueError, match="Room|受管")):
        async with host.running(managed=True):
            pytest.fail("错误描述不应启动")
    assert not host.calls and not host.registrations


@pytest.mark.parametrize(
    "revoke",
    ["room_chat_read", "room_chat_send", "room_attachment_abort", "room_human_input_respond"],
)
async def test_managed_declaration_requires_its_grants(host, revoke):
    with pytest.RaisesGroup(pytest.RaisesExc(ValueError, match="Room|room_chat")):
        async with host.running(managed=True, revoke=(revoke,)):
            pytest.fail("未授权路由不应发布")
    assert not host.calls and not host.registrations


def test_packaged_profiles_are_independent_of_the_live_descriptor():
    for feature, key, value in (
        ("project", "scheme", "agent-templates"),
        ("abilities", "resource", "/"),
        ("abilities", "rpc_request_actions", ["room_chat_send"]),
    ):
        profiles = load_contract()["rooms"]
        profiles[feature][key] = value
        with pytest.raises(ValueError, match="Room"):
            check_profiles(profiles)


async def test_direct_invocation_cannot_bypass_browser_or_scheme_grants(host, sample):
    async with host.running(chat=False, revoke=("room_attachment_abort",)):
        stranger = replace(BROWSER, principal="other")
        with pytest.raises(ProviderFault) as exc:
            host.open(stranger, "/browser")
        assert exc.value.code == "ACCESS_DENIED"
        for ctx, action in (
            (stranger, "room_archive"),
            (replace(BROWSER, scheme_id="agent-templates"), "room_archive"),
            (BROWSER, "room_attachment_reserve"),
            *((BROWSER, name) for name in CHAT),
        ):
            with pytest.raises(ProviderFault) as exc:
                await host.invoke(ctx, action, {**sample.scope, "expected_revision": 0})
            assert (exc.value.code, exc.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
        assert not host.calls
        assert host.rows("SELECT archived, revision FROM rooms WHERE room_id=?", sample.room) == [
            (0, 0)
        ]


async def test_single_room_read_keeps_independent_attachment_permission(host, sample):
    async with host.running():
        token = await host.request("room_attachment_reserve", sample.scope, changed=True)
        upload = await host.request(
            "room_attachment_begin", {**token, "filename": "sample.txt"}, changed=True
        )
        await host.request("room_attachment_append", {**upload, "data": "YWJj"}, changed=True)
        record = await host.request("room_attachment_finish", upload, changed=True)
    async with host.running(chat=False, revoke=tuple(ALL - {"room_attachment_read"})):
        path = f"/projects/{sample.project}/rooms/{sample.room}"
        assert host.open(BROWSER, path)["actions"] == ["room_attachment_read"]
        assert not ALL.intersection(host.open(BROWSER, "/browser")["actions"])
        body = {"attachment_id": record["attachment_id"]}
        assert (
            await host.request("room_attachment_read", {**body, "metadata_only": True}, path=path)
            == record
        )
        assert await host.request("room_attachment_read", body, path=path) == {
            **record,
            "offset": 0,
            "next_offset": None,
            "data": "YWJj",
        }
        with pytest.raises(ProviderFault) as exc:
            await host.invoke(BROWSER, "room_attachment_read", {**sample.scope, **body})
        assert (exc.value.code, exc.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")


async def test_unpublished_service_keeps_resource_grants(host, sample, monkeypatch):
    monkeypatch.setattr(harness, "_managed_publication", lambda _: None)
    async with host.running(managed=True):
        with pytest.raises(ProviderFault) as exc:
            host.open(BROWSER, "/browser")
        assert exc.value.code == "ACCESS_DENIED"
        path = f"/projects/{sample.project}/rooms/{sample.room}"
        assert (await host.request("room_get", {}, path=path))["room_id"] == sample.room


def test_dispatch_inventory_and_legacy_coverage(tmp_path: Path) -> None:
    """用独立清单验证方法、输入输出类型、准入互斥和未迁移项。"""
    from ghrah_subject.bootstrap import validation
    from ghrah_subject.bootstrap.declarations import LARGE_PAYLOADS, SCHEMES, TEMPLATE_PAYLOADS
    from ghrah_subject.routing.actions import Action

    with open_database(tmp_path / "rooms.db") as db:
        project = protocol.ProjectProtocol(db, data_dir=tmp_path)
        with closing(project.attachments), closing(project.appearance):
            old = project.legacy_actions
            assert project.actions - old == {
                "room_list",
                "room_get",
                "room_create",
                "room_update",
                "room_archive",
                "room_restore",
                *ATTACHMENTS,
                *UPLOAD.values(),
            }
    legacy = validation.legacy_actions(old, agent_enabled=False)
    assert len(legacy) == 68
    assert not set(Action).intersection(legacy)

    def check(old):
        validation.validate_contract(
            load_contract(), SCHEMES, Action, old, TEMPLATE_PAYLOADS, LARGE_PAYLOADS
        )

    check(legacy)
    expected = {}
    for prefix, facade, methods in (
        (
            "template",
            "TemplateFacade",
            "list get revisions members endpoints member_options create update archive",
        ),
        ("project_agent", "ProjectAgentFacade", "create"),
        ("room", "RoomDirectoryFacade", "list get create update archive restore"),
        ("room_member", "RoomMemberFacade", "list add remove set_default_branch"),
        ("room_attachment", "RoomAttachmentFacade", "read reserve begin append finish abort"),
        ("room_chat", "RoomHistoryFacade", "read"),
        ("room_chat", "RoomChatFacade", "send archive_history"),
        ("room_human_input", "RoomChatFacade", "respond"),
    ):
        for method in methods.split():
            name = f"{prefix}_{method}"
            dto = "".join(part.title() for part in name.removesuffix("_history").split("_"))
            expected[name] = (facade, method, dto + "InputDTO", dto + "OutputDTO")
    index = dispatch.index_routes(routes.ROUTES)
    assert len(expected) == 30
    assert {
        name: (r.facade.__name__, r.handler.__name__, r.input.__name__, r.output.__name__)
        for name, r in index.items()
    } == expected
    assert {k for k in expected if k.startswith("room_")} == ALL
    assert protocol.REQUEST_ACTIONS == {"project_create", "workspace_attach"}
    assert protocol.ADMISSION_WRITES & ALL == {
        "room_member_add",
        "room_member_remove",
        "room_member_set_default_branch",
        "room_archive",
        "room_restore",
        "room_chat_send",
        "room_chat_archive_history",
        "room_human_input_respond",
    }
    schemes = harness.manifest("subject-project-v2/services/subject.toml")["schemes"]
    declared = {name for spec in schemes.values() for name in spec["actions"]}
    # 受管清单把传统生命周期入口 publish 发布为 publish_ui。
    assert "publish_ui" in declared and "publish" not in declared
    assert len(declared) == 98
    assert declared - set(expected) == (set(legacy) - {"publish"}) | {"publish_ui"}
    for action in (*expected, *legacy):
        with pytest.raises(ValueError, match=action):
            check([*legacy, action])
