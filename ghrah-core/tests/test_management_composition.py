"""从真实管理宿主检查动作许可、共享写入路径和效果回执。"""

import asyncio
from contextlib import closing
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from ghrah.ability_management.service import AbilityManagement
from ghrah.bootstrap.application import SCHEMES, CoreApplication
from ghrah.builtin_abilities.core_host import BRANCH_INFO
from ghrah.legacy.ability.package.host import PackageHosts
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.routing import Action
from ghrah.routing.vo_contract import VO_TYPES
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.provider import ProviderFault

OPERATOR = Subject("ghrah", "operator", "user")
LIMITED = Subject("ghrah", "limited", "user")
SUBJECT = Subject("ghrah", "subject", "service")
ADMIN = ProviderContext(OPERATOR.ref, "session", "ops", None, "ability", "ability")
PROJECT = replace(
    ADMIN,
    principal=SUBJECT_PRINCIPAL,
    caller_domain_id="project",
    scheme_id="agent",
    provider_object_id="agent",
)
ROOM = replace(PROJECT, scheme_id="message", provider_object_id="message")
MANAGER = replace(ADMIN, scheme_id="agent", provider_object_id="agent")
REF = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
ASK = {"package": "ghrah.human_input", "version": "0.1.0", "member": "ask"}


def _configuration(tmp_path):
    def rule(subject, actions):
        return {
            "rule_id": subject.subject_id,
            "resource": "core",
            "namespace_id": "system",
            "subject": subject.ref,
            "actions": actions,
        }

    return {
        "data_dir": str(tmp_path),
        "ability_install_root": str(tmp_path / "installed"),
        "administrator": OPERATOR.ref,
        "service_id": "core",
        "identities": {
            "subjects": [asdict(OPERATOR), asdict(SUBJECT), asdict(LIMITED)],
            "groups": [],
            "scopes": [],
            "namespaces": [{"namespace_id": "system", "owner": OPERATOR.ref}],
            "grant_lifetime": {"mode": "instance"},
            "access": [
                rule(LIMITED, ["agent_create", "agent_get"]),
                rule(OPERATOR, [name for scheme in SCHEMES for name in scheme["actions"]]),
                rule(
                    SUBJECT,
                    [
                        "agent_create",
                        "agent_creation_get",
                        "agent_get",
                        "catalog_list",
                        "project_agent_ability_list",
                        "project_agent_ability_grant",
                        "project_agent_ability_revoke",
                        "project_agent_ability_bind",
                        "project_agent_ability_unbind",
                        "project_agent_ability_update_members",
                        "room_message_append",
                        "room_branch_check",
                        "project_agent_branch_default",
                        "agent_history_events",
                        "agent_turn_pause",
                    ],
                ),
            ],
        },
        "executors": {
            "tools": {
                "contract": "tools/v1",
                "path": "/tools",
                "delegation": {"namespaces": ["demo"]},
            }
        },
    }


@pytest.fixture
async def application(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        async with asyncio.TaskGroup() as tasks:
            app = CoreApplication(
                worker=SimpleNamespace(caller=None),
                client=None,
                tasks=tasks,
                core=core,
                config=_configuration(tmp_path),
                publish_action="publish",
            )
            app.provider = SimpleNamespace(bound={row["name"]: row for row in SCHEMES})
            try:
                yield app, core
            finally:
                await app.scheduler.close()
                app.abilities.close()


async def test_resource_grants_keep_project_writes_separate(application):
    app, _ = application
    ability = app.open_resource(replace(PROJECT, scheme_id="ability"), "/")
    assert ability["actions"] == ["catalog_list"]
    assert "project_agent_ability_grant" in app.open_resource(PROJECT, "/")["actions"]
    assert (
        "project_agent_ability_grant"
        not in app.open_resource(replace(ADMIN, scheme_id="agent"), "/")["actions"]
    )
    assert "ability_grant" in app.open_resource(ADMIN, "/")["actions"]
    with pytest.raises(ProviderFault) as error:
        app.open_resource(replace(ADMIN, principal="stranger"), "/")
    assert error.value.code == "ACCESS_DENIED"


async def test_ability_mutations_report_only_real_changes_and_rollback(application):
    app, core = application
    agent = core.agents.create("助手", "worker").agent_id

    async def call(action, **kwargs):
        return await app.host.invoke(ADMIN, action, {"agent_id": agent, **kwargs})

    async def twice(action, **kwargs):
        first = await call(action, **kwargs)
        again = await call(action, **kwargs)
        assert (first.reported_effect, again.reported_effect) == ("EFFECT_OCCURRED", "NO_EFFECT")
        return first.value, again.value

    page = await app.host.invoke(ADMIN, "agent_list", {})
    assert page.value["items"] == [{"agent_id": agent, "name": "助手"}]
    assert page.reported_effect == "NO_EFFECT"
    with pytest.raises(ProviderFault) as denied:
        await call("ability_bind", ref=REF, name="info")
    assert (denied.value.code, denied.value.effect) == ("ABILITY_DENIED", "NO_EFFECT")
    await twice("ability_grant", ref=REF)
    first, second = await twice("ability_bind", ref=REF, name="info")
    assert first == second and first["binding_id"]
    inspection = await call("ability_inspect", ref=REF)
    assert inspection.value["allowed"] and inspection.value["bindings"] == ["info"]
    assert inspection.value["grantable"] and inspection.value["bindable"]
    before = (await call("ability_bindings")).value
    for version, bindings, code in (
        ("0" * 64, [], "BINDING_VERSION_CONFLICT"),
        (before["version"], [{"ref": REF, "name": "renamed"}, {"ref": ASK}], "ABILITY_DENIED"),
    ):
        with pytest.raises(ProviderFault) as failed:
            await call("ability_bindings_replace", expected_version=version, bindings=bindings)
        assert (failed.value.code, failed.value.effect) == (code, "NO_EFFECT")
        assert (await call("ability_bindings")).value == before
    saved = await call(
        "ability_bindings_replace", expected_version=before["version"], bindings=[{"ref": REF}]
    )
    assert saved.reported_effect == "EFFECT_OCCURRED"
    repeated = await call(
        "ability_bindings_replace", expected_version=saved.value["version"], bindings=[{"ref": REF}]
    )
    assert repeated.reported_effect == "NO_EFFECT" and repeated.value == saved.value
    await twice("ability_unbind", name=REF["member"])
    await twice("ability_revoke", ref=REF)
    members = [{"ref": REF, "visible": True, "bind": True}]
    await twice("ability_members_update", members=members)
    snapshot = core.abilities.instance_member_snapshot(agent)
    with pytest.raises(ProviderFault) as duplicate:
        await call("ability_members_update", members=members * 2)
    assert duplicate.value.code == "INVALID_ARGUMENT"
    assert core.abilities.instance_member_snapshot(agent) == snapshot


async def test_delegated_host_scope_and_upload_owner(application):
    app, core = application
    host = Subject("ghrah", "tools", "service").ref
    args = {"principal": host, "contract": "tools/v1", "enabled": False, "effects_for": None}
    with pytest.raises(ProviderFault) as error:
        await app.host.invoke(ADMIN, "ability_host_configure", {**args, "contract": "bad"})
    assert error.value.code == "ACCESS_DENIED"
    for effect in ("EFFECT_OCCURRED", "NO_EFFECT"):
        result = await app.host.invoke(ADMIN, "ability_host_configure", args)
        assert result.value == {"enabled": False} and result.reported_effect == effect
    assert not core.abilities.registry.component_hosts()[host]["enabled"]
    upload = await app.host.invoke(ADMIN, "import_begin", {"filename": "ok.zip"})
    with pytest.raises(ProviderFault) as foreign:
        await app.host.invoke(
            replace(ADMIN, caller_domain_id="foreign"), "import_abort", upload.value
        )
    assert foreign.value.code == "NOT_FOUND"
    await app.host.invoke(ADMIN, "import_abort", upload.value)


async def test_production_ability_calls_do_not_enter_legacy_dispatch(application):
    app, core = application
    agent = core.agents.create("助手", "worker").agent_id
    with (
        patch.object(app.abilities.api, "invoke", side_effect=AssertionError("兼容入口")),
        patch.object(app.abilities, "import_action", side_effect=AssertionError("导入再次分发")),
        patch.object(core.abilities, "grant", wraps=core.abilities.grant) as grant,
    ):
        await app.host.invoke(ADMIN, "ability_grant", {"agent_id": agent, "ref": REF})
        grant.assert_called_once()
        await app.host.invoke(ADMIN, "catalog_import_status", {})


async def _create(app, ctx, **kwargs):
    arguments = {"name": "测试助手", "request_id": "create-one", **kwargs}
    created = await app.host.invoke(ctx, "agent_create", arguments)
    again = await app.host.invoke(ctx, "agent_create", arguments)
    assert created.reported_effect == "EFFECT_OCCURRED" and again.reported_effect == "NO_EFFECT"
    assert created.value == again.value
    target = {"agent_id": created.value["agent_id"]}
    state = await app.host.invoke(ctx, "agent_get", target)
    return {**target, "branch_id": state.value["default_branch_id"]}


async def test_managed_agent_ownership_history_control_and_completion(application):
    app, _ = application
    ctx = MANAGER
    target = await _create(app, ctx)
    agent = {"agent_id": target["agent_id"]}
    for action, args in (
        ("agent_get", agent),
        ("agent_history_events", agent),
        ("agent_turn_pause", target),
    ):
        with pytest.raises(ProviderFault) as foreign:
            await app.host.invoke(PROJECT, action, args)
        assert (foreign.value.code, foreign.value.effect) == ("AGENT_NOT_FOUND", "NO_EFFECT")
    history = await app.host.invoke(ctx, "agent_history_events", agent)
    assert "through" in history.value
    paused = await app.host.invoke(ctx, "agent_turn_pause", target)
    assert paused.value == {"state": "idle", "changed": False}
    for action, args in (
        ("agent_history_events", {**agent, "offset": 1}),
        ("agent_turn_abort", target),
    ):
        with pytest.raises(ProviderFault) as invalid:
            await app.host.invoke(ctx, action, args)
        assert invalid.value.code == "INVALID_ARGUMENT"
    for caller in (PROJECT, replace(ctx, caller_domain_id=None)):
        with pytest.raises(ProviderFault) as denied:
            await app.host.invoke(caller, "agent_turn_completion", {"address": {}})
        assert denied.value.code == "ACCESS_DENIED"


async def test_project_members_and_room_share_subject_ownership(application):
    app, core = application
    foreign = await _create(app, MANAGER)
    agent = {"agent_id": foreign["agent_id"]}
    for context, action, args in (
        (PROJECT, "project_agent_ability_grant", {**agent, "ref": REF}),
        (PROJECT, "project_agent_branch_default", agent),
        (ROOM, "room_branch_check", foreign),
    ):
        with pytest.raises(ProviderFault) as error:
            await app.host.invoke(context, action, args)
        assert (error.value.code, error.value.effect) == ("AGENT_NOT_FOUND", "NO_EFFECT")
    target = await _create(app, PROJECT, visible_abilities=[{**REF, "kind": "operation"}])
    agent = {"agent_id": target["agent_id"]}
    branch = await app.host.invoke(PROJECT, "project_agent_branch_default", agent)
    assert branch.value["branch_id"] == target["branch_id"]
    checked = await app.host.invoke(
        ROOM,
        "room_branch_check",
        target,
    )
    assert checked.value["branch_id"] == target["branch_id"]
    for change in (True, False):
        granted = await app.host.invoke(
            PROJECT, "project_agent_ability_grant", {**agent, "ref": REF}
        )
        assert granted.value["changed"] is change
        assert granted.reported_effect == ("EFFECT_OCCURRED" if change else "NO_EFFECT")
    before = core.abilities.instance_member_snapshot(target["agent_id"])
    with pytest.raises(ProviderFault) as version:
        await app.host.invoke(
            PROJECT, "project_agent_ability_grant", {**agent, "ref": {**REF, "version": "0.2.0"}}
        )
    assert version.value.code == "ABILITY_VERSION_MISMATCH"
    assert before == core.abilities.instance_member_snapshot(target["agent_id"])


async def test_room_submission_retries_after_rejected_target(application):
    app, _ = application
    target = await _create(app, PROJECT)
    request = {
        **target,
        "project_id": "a" * 32,
        "room_id": "b" * 32,
        "client_request_id": "first",
        "text": "开始",
        "allow_new": True,
    }
    with pytest.raises(ProviderFault) as error:
        await app.host.invoke(ROOM, "room_message_append", {**request, "purpose": "targeted"})
    assert (error.value.code, error.value.effect) == ("INVALID_ARGUMENT", "NO_EFFECT")
    receipt = await app.host.invoke(ROOM, "room_message_append", request)
    replay = await app.host.invoke(ROOM, "room_message_append", {**request, "allow_new": False})
    assert (receipt.reported_effect, replay.reported_effect) == ("EFFECT_OCCURRED", "NO_EFFECT")
    assert receipt.value["message_id"] == replay.value["message_id"]
    assert receipt.value["deliveries"] == replay.value["deliveries"]
    assert len(receipt.value["deliveries"]) == 1


async def test_creation_receipt_uses_only_authorized_session(application):
    app, _ = application
    target = await _create(app, MANAGER)
    key = {"request_id": "create-one"}
    action = "agent_creation_get"
    found = await app.host.invoke(MANAGER, action, key)
    assert found.reported_effect == "NO_EFFECT"
    assert found.value == {
        **key,
        "state": "committed",
        "agent_id": target["agent_id"],
        "retirement_state": "live",
    }
    other = await app.host.invoke(PROJECT, action, key)
    assert other.value == {**key, "state": "absent"} and other.reported_effect == "NO_EFFECT"
    with pytest.raises(ProviderFault) as denied:
        await app.host.invoke(replace(MANAGER, principal=LIMITED.ref), action, key)
    assert (denied.value.code, denied.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")


async def test_production_routes_and_instances_are_shared(application):
    app, _ = application

    routes = app.host.dispatcher.routes
    assert set(routes) == set(VO_TYPES) == set(Action)
    assert len(routes) == len(set(VO_TYPES.values())) == 82
    assert "api" not in vars(app.abilities)
    assert app.agent_manager._abilities is app.project_abilities._members is app.abilities.members
    assert app.managed_agents._commands is app.agent_manager._commands
    assert app.agent_manager._commands._execution is app.scheduler
    assert app.managed_agents._runtime._management is app.admissions._management
    assert app.admissions._management._library is app.abilities.library


@pytest.mark.parametrize(
    "failure",
    [
        "ghrah.ability_management.service.AbilityImportService",
        "ghrah.bootstrap.application.validate_contract",
    ],
)
def test_partial_build_releases_acquired_library(tmp_path, failure):
    with (
        open_core(tmp_path / "core.db") as core,
        patch.object(
            AbilityLibrary, "close", autospec=True, side_effect=AbilityLibrary.close
        ) as closed,
        patch(failure, side_effect=RuntimeError("装配失败")),
        pytest.raises(RuntimeError, match="装配失败"),
    ):
        CoreApplication(
            worker=SimpleNamespace(caller=None),
            client=None,
            tasks=asyncio.TaskGroup(),
            core=core,
            config=_configuration(tmp_path),
            publish_action="publish",
        )
    closed.assert_called_once()


async def test_provider_setup_failure_closes_pending_uploads_and_scheduler(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        async with asyncio.TaskGroup() as tasks:
            app = CoreApplication(
                worker=SimpleNamespace(caller=None, endpoint=None, enrollment=None),
                client=None,
                tasks=tasks,
                core=core,
                config=_configuration(tmp_path),
                publish_action="publish",
            )
            await app.host.invoke(ADMIN, "import_begin", {"filename": "pending.zip"})
            assert list(tmp_path.glob("ability-*"))
            with (
                patch("ghrah.bootstrap.application.Provider", side_effect=RuntimeError("登记失败")),
                patch.object(app.scheduler, "close", wraps=app.scheduler.close) as stop,
                patch.object(
                    app.abilities.library, "close", wraps=app.abilities.library.close
                ) as close,
                pytest.raises(RuntimeError, match="登记失败"),
            ):
                await app.serve()
            stop.assert_awaited_once()
            close.assert_called_once()
            assert not list(tmp_path.glob("ability-*"))


async def test_active_turn_requires_original_delivery_and_generation(application):
    app, core = application
    ctx = MANAGER
    target = await _create(app, ctx)
    core.messages.accept_external("viewer", BranchTarget(**target), Submission("job", "开始"))
    run = core.agents.attach_run(target["agent_id"], "run")
    turn = core.messages.claim(run, slots=1, allow_shared=True).turn
    current = await app.host.invoke(ctx, "agent_turn_pause", target)
    assert current.value["turn_id"] == turn.turn_id and "room_id" not in current.value
    request = {
        **target,
        "request_id": "pause",
        "mode": "soft",
        "turn_id": turn.turn_id,
        "instance_id": "run",
        "delivery_id": turn.delivery.delivery_id,
        "generation": turn.delivery.execution_generation,
    }
    for stale in (
        {"generation": request["generation"] + 1},
        {"delivery_id": "other"},
        {"instance_id": "other"},
    ):
        with pytest.raises(ProviderFault) as error:
            await app.host.invoke(ctx, "agent_turn_pause", {**request, **stale})
        assert error.value.effect == "NO_EFFECT"
        assert (await app.host.invoke(ctx, "agent_turn_pause", target)).value == current.value
    for effect in ("EFFECT_OCCURRED", "NO_EFFECT"):
        paused = await app.host.invoke(ctx, "agent_turn_pause", request)
        assert paused.reported_effect == effect
        assert paused.value["state"] == "pausing" and "room_id" not in paused.value


def test_first_reload_failure_withdraws_partially_published_tools(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        registry = core.abilities.registry

        def fail(*args):
            assert registry.online(BRANCH_INFO)
            raise RuntimeError("包挂载失败")

        with (
            patch.object(PackageHosts, "sync", side_effect=fail),
            pytest.raises(RuntimeError, match="包挂载失败"),
        ):
            AbilityManagement(core, _configuration(tmp_path))
        assert not registry.online(BRANCH_INFO)
        # 同一进程可以重新装配，旧实例不应占用执行器。
        with closing(AbilityManagement(core, _configuration(tmp_path))):
            assert registry.online(BRANCH_INFO)
        assert not registry.online(BRANCH_INFO)


async def test_initial_member_permissions_precede_creation(application):
    app, core = application
    ctx = replace(MANAGER, principal=LIMITED.ref)
    for key in ("abilities", "visible_abilities"):
        with pytest.raises(ProviderFault) as denied:
            await app.host.invoke(
                ctx,
                "agent_create",
                {
                    "name": "测试助手",
                    "request_id": "create-one",
                    key: [{**REF, "kind": "operation"}],
                },
            )
        assert (denied.value.code, denied.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
        assert not list(core.agents.list())
    await _create(app, ctx)
