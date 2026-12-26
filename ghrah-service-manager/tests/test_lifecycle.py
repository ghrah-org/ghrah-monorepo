# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""从声明到回执核对管理动作，拒绝用空对象代替必须的证据。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_service_manager.activation import Instance
from ghrah_service_manager.manifest import Service
from ghrah_service_manager.services import ServiceManager

LIFECYCLE = "ghrah.service-lifecycle/v1"
CORE = "ghrah.core.agent/v1"
ABILITY = "ghrah.abilities/v1"
OBSERVER = "ghrah.observer.registry/v1"
MODEL = "ghrah.project-agent-model/v1"
AGENT = {"agent_id": "a" * 32, "project_id": "b" * 32}
IDENTITY = {**AGENT, "instance_id": "c" * 32}


def service(contract, *actions, observer=False, deps=(), **kwargs):
    specs = [{"name": "api", "contract": contract, "actions": list(actions)}]
    if observer:
        specs.append({"name": "registry", "contract": OBSERVER, "actions": ["register"]})
    return Service(SimpleNamespace(key="worker", kind="service"), deps, specs, (), **kwargs)


@pytest.mark.parametrize(
    "contract,action,args,bad,good",
    [
        (CORE, "admit", IDENTITY, {}, {"instance_id": IDENTITY["instance_id"]}),
        (
            CORE,
            "admit",
            IDENTITY,
            {"instance_id": "d" * 32},
            {"instance_id": IDENTITY["instance_id"]},
        ),
        (ABILITY, "admit_executor", {}, {"changed": 1}, {"changed": False}),
        (ABILITY, "withdraw_executor", {}, {}, {"changed": True}),
        (LIFECYCLE, "publish_executor", {}, {"changed": True}, {"changed": False, "revision": 1}),
        (
            LIFECYCLE,
            "publish_executor",
            {},
            {"changed": True, "revision": True},
            {"changed": True, "revision": 1},
        ),
        (
            LIFECYCLE,
            "publish_ui",
            {},
            {"registered": False, "changed": False},
            {"registered": True, "changed": False},
        ),
        (LIFECYCLE, "publish_ui", {}, {"registered": True}, {"registered": True, "changed": True}),
        (LIFECYCLE, "check_agent_start", AGENT, {}, {"allowed": False}),
        (LIFECYCLE, "check_agent_start", AGENT, {"allowed": 1}, {"allowed": True}),
        (
            LIFECYCLE,
            "check_agent_start",
            AGENT,
            {"allowed": True, "recovery": "pause"},
            {"allowed": False, "recovery": "pause"},
        ),
        (
            LIFECYCLE,
            "check_agent_start",
            AGENT,
            {"allowed": False, "recovery": "resume"},
            {"allowed": False, "recovery": "drop"},
        ),
        (OBSERVER, "ready", {}, {"observer_url": ""}, {"observer_url": "http://localhost:8080"}),
        (OBSERVER, "admit", {}, {}, {"admitted": False}),
        (OBSERVER, "withdraw", IDENTITY, {"withdrawn": "yes"}, {"withdrawn": True}),
    ],
)
async def test_hook_requires_evidence_for_selected_contract(contract, action, args, bad, good):
    client = AsyncMock()
    spec = (
        service(LIFECYCLE, action, observer=True)
        if contract == OBSERVER
        else service(contract, action)
    )
    manager = ServiceManager(client, {"host": spec})
    target = Instance({"domain_id": "domain"}, handles={"api": "handle"})
    client.call.side_effect = [bad, good]
    with pytest.raises(ValueError, match=action):
        await manager._hook("host", action, args, target)
    assert await manager._hook("host", action, args, target) == good


@pytest.mark.parametrize(
    "contract,action",
    [
        (LIFECYCLE, "ready"),
        (LIFECYCLE, "publish"),
        (LIFECYCLE, "admit"),
        (LIFECYCLE, "withdraw"),
        (CORE, "admit"),
        (CORE, "withdraw"),
    ],
)
async def test_hook_without_required_result_fields_accepts_empty_object(contract, action):
    client = AsyncMock()
    client.call.side_effect = [{}, None]
    manager = ServiceManager(client, {"host": service(contract, action)})
    target = Instance({"domain_id": "domain"}, handles={"api": "handle"})
    assert await manager._hook("host", action, {}, target) == {}
    with pytest.raises(ValueError, match=action):
        await manager._hook("host", action, {}, target)


@pytest.fixture
def client():
    client = AsyncMock()
    records = {}

    def spawn(key, kind, *, spawn_key, **kwargs):
        ref = f"d{len(records)}"
        records[ref] = {
            "domain_id": ref,
            "service_key": key,
            "spawn_key": spawn_key,
            "pid": len(records) + 1,
            "reaped": False,
            "state": "ready",
        }
        return records[ref].copy()

    def register(ref, specs, initial):
        return {
            "scheme_handles": {s["name"]: records[ref]["service_key"] for s in specs},
            "scheme_refs": {s["name"]: {"domain_id": ref, "scheme_id": s["name"]} for s in specs},
        }

    client.spawn.side_effect = spawn
    client.register.side_effect = register
    client.kill.side_effect = lambda ref: {**records[ref], "reaped": True, "exit_code": 0}
    client.process_snapshot.side_effect = lambda: {
        "domains": list(records.values()),
        "policy_requests": [],
    }
    return client


@pytest.fixture
async def agents(client, tmp_path):
    from ghrah_service_manager.agent_intents import open_agent_intents

    worker = service(LIFECYCLE, "ready", deps=("core", "tools"))
    worker.schemes.append({"name": "model", "contract": MODEL, "actions": ["step"]})
    services = {
        "tools": service(LIFECYCLE, "admit", "withdraw", "check_agent_start"),
        "core": service(CORE, "admit", "withdraw"),
        "template": worker,
    }
    with open_agent_intents(tmp_path) as intents:
        manager = ServiceManager(client, services, "template", intents)
        manager.namespace = "names"
        await manager.start("tools")
        await manager.start("core")
        yield manager
        await manager.shutdown()


@pytest.mark.parametrize(
    "change",
    [
        {"agent_id": "e" * 32},
        {"project_id": "f" * 32},
        {"instance_id": "1" * 32},
        {},
        {"config_revision": -1},
        {"config_revision": False},
        {"config_revision": "1"},
    ],
)
async def test_bad_project_ready_prevents_binding_or_admission(agents, change):
    client = agents.client

    def call(handle, action, args):
        assert action == "ready"
        return {**args, **({"config_revision": 0} if change else {}), **change}

    client.call.side_effect = call
    with pytest.raises(ValueError, match="ready"):
        await agents.project_agent("start", AGENT)
    client.call.assert_awaited_once()
    client.kill.assert_awaited_once_with("d2")
    assert (await agents.project_agent("status", AGENT))["desired_state"] == "running"


async def test_project_model_binding_must_match_spawn_domain(agents):
    client = agents.client
    original = client.register.side_effect

    def foreign(*args):
        record = original(*args)
        record["scheme_refs"]["model"]["domain_id"] = "foreign"
        return record

    client.register.side_effect = foreign
    client.call.side_effect = lambda handle, action, args: {**args, "config_revision": 0}
    with pytest.raises(ValueError, match="模型方案"):
        await agents.project_agent("start", AGENT)
    client.call.assert_awaited_once()


@pytest.mark.parametrize("wrong_receipt", [False, True])
async def test_admit_tools_before_core_and_withdraw_by_original_identity(agents, wrong_receipt):
    calls = []

    def call(handle, action, args):
        calls.append((handle, action, args))
        if action == "ready":
            return {**args, "config_revision": 0}
        if handle == "core" and action == "admit":
            return {"instance_id": "old" if wrong_receipt else args["instance_id"]}
        return {}

    agents.client.call.side_effect = call
    if wrong_receipt:
        with pytest.raises(ValueError, match="core/admit"):
            await agents.project_agent("start", AGENT)
    else:
        ready = await agents.project_agent("start", AGENT)
        assert ready["phase"] == "ready"
        ready["details"]["instance_id"] = "not-the-instance"
        await agents.project_agent("stop", AGENT)
    assert [(host, action) for host, action, _ in calls] == [
        ("project-agent:" + AGENT["agent_id"], "ready"),
        ("names", "bind"),
        ("tools", "admit"),
        ("core", "admit"),
        ("core", "withdraw"),
        ("tools", "withdraw"),
        ("names", "unbind"),
    ]
    identity = calls[0][2]
    target = {
        "domain_id": "d2",
        "instance_id": identity["instance_id"],
        "agent_id": AGENT["agent_id"],
    }
    path = "/scheme/agent-model/" + identity["instance_id"]
    assert calls[1][2]["path"] == calls[6][2]["path"] == path
    assert calls[2][2] == {
        **identity,
        "domain_id": "d2",
        "config_revision": 0,
        "service": "project-agent:" + AGENT["agent_id"],
    }
    assert calls[3][2] == {**target, "config_revision": 0, "model_path": path}
    assert calls[4][2] == target
    assert calls[5][2] == {**identity, "domain_id": "d2"}


async def test_invalid_restore_receipt_is_observable_and_does_not_change_intent(agents):
    agents.agent_intents.set_running(AGENT, True)
    agents.client.call.return_value = {"allowed": "true"}
    await agents._restore_agents("tools")
    status = await agents.project_agent("status", AGENT)
    assert status["phase"] == "failed" and "check_agent_start" in status["error"]
    assert agents.agent_intents.running() == [AGENT]
    assert agents.client.spawn.await_count == 2


async def test_observer_malformed_publication_is_isolated_then_recovers_with_new_generation(client):
    from ghrah_kernel.client import RemoteError
    from ghrah_kernel.protocol import ErrorRecord

    publisher = service(LIFECYCLE, "publish_ui", observer_target="observer")
    gateway = service(LIFECYCLE, "ready", "admit", "withdraw", observer=True)
    attempts = []

    def call(handle, action, args):
        if action == "ready":
            return {"observer_url": "http://127.0.0.1:8000"}
        if action == "publish_ui":
            attempts.append(args["generation"])
            if len(attempts) == 1:
                return {}
            if len(attempts) == 2:
                raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "未收到回执"))
            return {"registered": True, "changed": False}
        return {"admitted": False} if action == "admit" else {"withdrawn": True}

    client.call.side_effect = call
    manager = ServiceManager(client, {"publisher": publisher, "observer": gateway})
    await manager.boot(("observer", "publisher"), agent_subject=None)
    status = manager.runtime_status()["publisher"]
    assert status["phase"] == "ready"
    assert status["observer_publication"]["phase"] == "failed"
    assert "publish_ui" in status["observer_publication"]["error"]
    await manager.stop("observer")
    await manager.start("observer")
    await manager._publications.initial()
    assert attempts == [1, 2, 2]
    status = manager.runtime_status()["publisher"]["observer_publication"]
    assert status["phase"] == "published" and status["error"] is None
    await manager.shutdown()


@pytest.fixture
def plan(tmp_path):
    from pathlib import Path

    from fixture_manifest import SOURCE_KERNEL, _providers
    from ghrah_service_manager.manifest import _assemble_manifest

    path = tmp_path / "distribution.toml"
    root = Path(__file__).resolve().parents[2]
    providers = _providers(
        path,
        [
            str(root / name)
            for name in (
                "ghrah-kernel/component.toml",
                "ghrah-observer-backend/component.toml",
                "ghrah-core/core-management.toml",
                "ghrah-subject/component.toml",
                "ghrah-subject/project-runtime.toml",
            )
        ],
    )
    raw = {
        "version": "test",
        "services": ["names", "observer", "subject", "core-abilities"],
        "settings": {
            "subject": {"data_dir": str(tmp_path / "project"), "executor_target": "core-abilities"}
        },
        "project_agents": {"subject": "subject", "template": "project-agent-runtime"},
    }

    def assemble():
        return _assemble_manifest(path, raw, providers, {}, {}, kernel=SOURCE_KERNEL)

    return providers, assemble


def test_preflight_confines_control_and_storage_to_selected_subject(plan, tmp_path):
    import json

    from ghrah_service_manager.agent_control import configure

    _, assemble = plan
    distribution = assemble()
    configured, token = configure(distribution, tmp_path / "control")
    assert configured.project_agents.data_dir == tmp_path / "project"
    assert not (tmp_path / "project").exists()
    for record in configured.host["launches"]:
        settings = json.loads(record["configuration"])
        if record["key"] == "subject":
            assert settings["agent_control"]["token"] == token
            assert "init_protected" in settings["instance_storage"]
        else:
            assert "agent_control" not in settings
    assert all(token not in item["configuration"] for item in distribution.host["launches"])


@pytest.mark.parametrize(
    "owner,scheme,action",
    [
        ("project-agent-runtime", "lifecycle", "ready"),
        ("project-agent-runtime", "project-agent-model", "step"),
        ("subject", "lifecycle", "check_agent_start"),
        ("subject", "lifecycle", "admit"),
        ("subject", "lifecycle", "withdraw"),
        ("subject", "lifecycle", "publish_executor"),
        ("core-abilities", "agent", "admit"),
        ("core-abilities", "agent", "withdraw"),
        ("core-abilities", "ability", "admit_executor"),
        ("core-abilities", "ability", "withdraw_executor"),
    ],
)
def test_required_action_checked_before_launch(plan, owner, scheme, action):
    providers, assemble = plan
    actions = providers[owner]["schemes"][scheme]["actions"]
    actions.remove(action)
    if not actions:
        actions.append("unrelated")
    with pytest.raises(ValueError, match=action):
        assemble()


@pytest.mark.parametrize(
    "change",
    ["wrong_kind", "wrong_subject", "foreign_contract", "duplicate_model", "missing_model"],
)
def test_template_identity_and_role_checked_before_launch(plan, change):
    providers, assemble = plan
    template = providers["project-agent-runtime"]
    if change == "wrong_kind":
        template["kind"] = "observer"
    elif change == "wrong_subject":
        template["requires_ready"].remove("subject")
    elif change == "foreign_contract":
        template["schemes"]["lifecycle"]["contract"] = "other/v1"
    elif change == "duplicate_model":
        template["schemes"]["other"] = template["schemes"]["project-agent-model"].copy()
    else:
        del template["schemes"]["project-agent-model"]
    with pytest.raises(ValueError, match="Project Agent|ready"):
        assemble()


@pytest.mark.parametrize(
    "owner,action",
    [
        ("project-agent-runtime", "ready"),
        ("core-abilities", "admit"),
        ("core-abilities", "withdraw_executor"),
        ("subject", "check_agent_start"),
        ("observer", "withdraw"),
    ],
)
def test_duplicate_actions_rejected_even_before_first_use(plan, owner, action):
    providers, assemble = plan
    providers[owner]["schemes"]["extra"] = {"contract": LIFECYCLE, "actions": [action]}
    with pytest.raises(ValueError, match=f"重复声明：{action}"):
        assemble()


@pytest.mark.parametrize("missing", ["publish_ui", "ready", "admit", "withdraw"])
def test_observer_publication_checks_both_roles(plan, missing):
    providers, assemble = plan
    publisher = providers["core-abilities"]
    publisher["observer_target"] = "observer"
    actions = publisher["schemes"]["lifecycle"]["actions"]
    actions.remove("publish")
    actions.append("publish_ui" if missing != "publish_ui" else "unrelated")
    if missing != "publish_ui":
        providers["observer"]["schemes"]["lifecycle"]["actions"].remove(missing)
    with pytest.raises(ValueError, match=missing):
        assemble()


def test_unselected_hook_is_optional_and_business_homonyms_are_ignored(plan):
    providers, assemble = plan
    template = providers["project-agent-runtime"]
    template["schemes"]["business"] = {
        "contract": "business/v1",
        "actions": ["ready", "publish_ui"],
    }
    service = assemble().services["project-agent-runtime"]
    assert service.lifecycle_scheme("ready") == "lifecycle"
    assert service.lifecycle_scheme("publish_ui") is None


async def test_executor_publication_owns_one_generation_even_with_ready_dependency(client):
    core = service(ABILITY, "admit_executor", "withdraw_executor")
    worker = service(LIFECYCLE, "publish_executor", deps=("core",), executor_target="core")
    calls = []

    def call(handle, action, args):
        calls.append((action, args))
        if action == "publish_executor":
            return {"changed": True, "revision": 1}
        return {"changed": False}

    client.call.side_effect = call
    manager = ServiceManager(client, {"worker": worker, "core": core})
    await manager.boot(("core", "worker"), agent_subject=None)
    status = manager.runtime_status()["worker"]
    assert status["phase"] == "ready" and status["executor_publication"]["phase"] == "published"
    await manager.stop("worker")
    await manager._publications.initial()
    assert [action for action, _ in calls] == [
        "admit_executor",
        "publish_executor",
        "withdraw_executor",
    ]
    assert calls[0][1] == calls[2][1]
    await manager.shutdown()


@pytest.mark.parametrize(
    "result",
    [
        {"instance_id": "old", "stopped": True},
        {"instance_id": IDENTITY["instance_id"], "stopped": 1},
        {"stopped": True},
    ],
)
async def test_project_workspace_withdrawal_cannot_confirm_another_instance(client, result):
    host = service(LIFECYCLE, "check_agent_start", "withdraw")
    manager = ServiceManager(client, {"host": host})
    instance = Instance({"domain_id": "d"}, handles={"api": "root"})
    client.call.side_effect = [
        result,
        {},
        {"instance_id": IDENTITY["instance_id"], "stopped": True},
    ]
    with pytest.raises(ValueError, match="withdraw"):
        await manager._hook("host", "withdraw", IDENTITY, instance)
    assert await manager._hook("host", "withdraw", IDENTITY, instance) == {}
    assert (await manager._hook("host", "withdraw", IDENTITY, instance))["stopped"]


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "mismatched"])
def test_control_token_requires_one_exact_subject_launch(plan, mutation):
    from ghrah_service_manager.agent_control import configure

    _, assemble = plan
    distribution = assemble()
    records = distribution.host["launches"]
    subject = next(item for item in records if item["key"] == "subject")
    if mutation == "missing":
        records.remove(subject)
    elif mutation == "duplicate":
        records.append(subject.copy())
    else:
        subject["configuration"] = '{"service_id":"other"}'
    with pytest.raises(ValueError, match="管理服务"):
        configure(distribution, "test")
