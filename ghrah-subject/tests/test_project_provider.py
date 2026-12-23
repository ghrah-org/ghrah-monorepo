import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from multiprocessing import Pipe
from pathlib import Path

import pytest
from fixture_manifest import load_manifest
from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection
from ghrah_service_manager.manifest import Distribution
from ghrah_service_manager.services import ServiceManager

ROOT = Path(__file__).resolve().parents[2]
BASE = "/scheme/project/default"
TEMPLATES = "/scheme/agent-template/default"


async def test_real_scheme_targets_scope_actions_and_survive_service_restart(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    for name in ("index.html", "style.css", "theme.css", "app.js", "vue.js", "project.js"):
        (assets / name).touch()
    demo = (ROOT / "examples/subject-project.toml").read_text()
    document = (
        demo.replace("../ghrah-", f"{ROOT}/ghrah-")
        .replace('".ghrah-data/subject-project"', json.dumps(str(tmp_path / "data")))
        .replace('"ghrah-observer-web/dist"', json.dumps(str(assets)))
        .replace('"ghrah-web-style/dist"', json.dumps(str(assets)))
        .replace('"ghrah-subject/web/dist"', json.dumps(str(assets)))
        .replace(
            '"workspace_update", "workspace_detach",',
            '"workspace_update", "workspace_detach", "template_create", "template_get",',
        )
    )
    manifest = tmp_path / "edition.toml"
    manifest.write_text(document)
    async with _running_provider(load_manifest(manifest)) as (manager, observer, denied):
        await _verify_restart(manager, observer, denied)


@asynccontextmanager
async def _running_provider(
    distribution: Distribution,
) -> AsyncIterator[tuple[ServiceManager, KernelClient, KernelClient]]:
    """按测试清单启动真实服务，分别提供观察端和无管理许可的调用方。"""
    catalog, _ = host_configuration(distribution.host)
    kernel = Kernel(launch_catalog=catalog, version=distribution.version)
    clients = []

    async def connect(name, role):
        own, peer = Pipe()
        token = secrets.token_hex(16)
        kernel.attach_caller(
            peer,
            token,
            role,
            principal=Subject("ghrah", name, "service").ref,
            resolution_scope="system",
        )
        client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own))))
        clients.append(client)
        await client.hello(token, requires_ns_root=role != "bootstrap")
        return client

    try:
        admin = await connect("init", "bootstrap")
        manager = ServiceManager(admin, distribution.services, names=distribution.names)
        try:
            for key in distribution.initial:
                await manager.enable(key)
            yield manager, await connect("observer", "observer"), await connect("subject", "peer")
        finally:
            await manager.shutdown()
            await admin.shutdown()
    finally:
        await kernel.aclose()
        await asyncio.gather(*(client.aclose() for client in clients))


async def _verify_restart(
    manager: ServiceManager, observer: KernelClient, denied: KernelClient
) -> None:
    with pytest.raises(RemoteError, match="显式许可"):
        await denied.open(BASE)
    root = await observer.open(BASE, actions=["project_create", "project_list"])
    first = await observer.call(root, "project_create", {"request_id": "one", "name": "甲"})
    second = await observer.call(root, "project_create", {"request_id": "two", "name": "乙"})
    rooms_a = f"{BASE}/projects/{first['project_id']}/rooms"
    rooms_b = f"{BASE}/projects/{second['project_id']}/rooms"
    scoped = await observer.open(rooms_a, actions=["room_create", "room_list"])
    with pytest.raises(RemoteError, match="归属不一致"):
        await observer.call(scoped, "room_list", {"project_id": second["project_id"]})
    room = await observer.call(scoped, "room_create", {"request_id": "room", "name": "会话"})
    with pytest.raises(RemoteError, match="没有该 Room"):
        await observer.open(f"{rooms_b}/{room['room_id']}")
    item = await observer.open(f"{rooms_a}/{room['room_id']}", actions=["room_get"])
    assert await observer.call(item, "room_get", {}) == room
    with pytest.raises(RemoteError, match="显式许可"):
        await denied.open(TEMPLATES, actions=["template_get"])
    template_handle = await observer.open(TEMPLATES, actions=["template_create", "template_get"])
    # 即便已授予模板读取许可，关闭浏览器发布时也只能走独立模板句柄。
    for path, action in (
        (BASE + "/browser", "template_get"),
        (BASE + "/browser", "project_agent_create"),
        (TEMPLATES, "template_update"),
    ):
        with pytest.raises(RemoteError):
            await observer.open(path, actions=[action])
    template = await observer.call(
        template_handle,
        "template_create",
        {
            "request_id": "template",
            "config": {"metadata": {"namespace": "demo", "name": "template"}},
        },
    )
    await manager.disable("subject")
    with pytest.raises(RemoteError):
        await observer.call(item, "room_get", {})
    await manager.enable("subject")
    current = await observer.open(rooms_a, actions=["room_list"])
    assert (await observer.call(current, "room_list", {}))["items"] == [room]
    reopened = await observer.open(TEMPLATES, actions=["template_get"])
    assert (
        await observer.call(
            reopened, "template_get", {"template_id": template["template_id"], "revision": 1}
        )
        == template
    )


def test_project_agent_and_message_contracts_match_components_and_distributions():
    import tomllib

    from ghrah_core.project_runtime.core_management import SCHEMES as CORE_SCHEMES
    from ghrah_subject.__main__ import SCHEMES as SUBJECT_SCHEMES

    def load(path):
        return tomllib.loads((ROOT / path).read_text(encoding="utf-8"))

    def scheme(specs, name):
        entry = next(item for item in specs if item["name"] == name)
        return {"contract": entry["contract"], "actions": entry["actions"]}

    project = scheme(SUBJECT_SCHEMES, "project")
    agent = scheme(CORE_SCHEMES, "agent")
    assert (
        project
        == load("ghrah-subject/component.toml")["providers"]["subject"]["schemes"]["project"]
    )
    assert (
        project == load("examples/subject-project-v2/services/subject.toml")["schemes"]["project"]
    )
    assert (
        agent
        == load("ghrah-core/core-management.toml")["providers"]["core-abilities"]["schemes"][
            "agent"
        ]
    )
    assert agent == load("ghrah-core/core-abilities.toml")["schemes"]["agent"]
    message = scheme(CORE_SCHEMES, "message")
    component = load("ghrah-core/core-management.toml")["providers"]["core-abilities"]
    assert message == component["schemes"]["message"]
    assert message == load("ghrah-core/core-abilities.toml")["schemes"]["message"]
    assert component["bindings"]["message"]["path"] == "/scheme/message/default"
    directed = {"message_send_from", "message_get_sent", "message_commit_managed"}
    assert directed | {"message_send", "message_get"} <= set(message["actions"])
    assert not any("message" in action for action in agent["actions"])
    shared = {
        "agent_create",
        "agent_get",
        "agent_configure",
        "agent_retire",
        "agent_branch_create",
        "agent_execution_configure",
    }
    lookup = "agent_creation_get"
    assert lookup in agent["actions"] and lookup not in project["actions"]
    minimal = load("examples/core-minimal/distribution.toml")
    assert all(lookup not in rule["actions"] for rule in minimal["access"])
    old = {"project_" + name for name in shared}
    assert shared <= set(agent["actions"])
    assert old.isdisjoint(agent["actions"])
    assert old - {"project_agent_retire"} <= set(project["actions"])
    for path in (
        "examples/subject-abilities.toml",
        "examples/ghrah/distribution.toml",
        "examples/subject-abilities-v2/distribution.toml",
    ):
        grants = set().union(
            *(
                rule["actions"]
                for rule in load(path)["access"]
                if rule.get("subject") == "subject" and rule["resource"] == "core-abilities"
            )
        )
        assert shared | directed | {lookup} <= grants and grants.isdisjoint(old)
        assert load(path)["settings"]["subject"]["agent_creation_recovery"] is True
        assert [
            (rule["subject"], rule["resource"])
            for rule in load(path)["access"]
            if lookup in rule["actions"]
        ] == [("subject", "core-abilities")]
        assert {"message_send", "message_get"}.isdisjoint(grants)
        if "services" in load(path) and isinstance(load(path)["services"], dict):
            binding = load(path)["services"]["core-abilities"]["bindings"]["message"]
            assert binding == {"path": "/scheme/message/default", "scheme": "message"}
        assert {
            "agent_start",
            "agent_stop",
            "admit",
            "withdraw",
            "ability_grant",
            "ability_bind",
        }.isdisjoint(grants)


def test_template_member_options_contract_routes_and_grants_stay_aligned():
    import tomllib

    from ghrah_subject.__main__ import SCHEMES as SUBJECT_SCHEMES
    from ghrah_subject.bootstrap.declarations import (
        LARGE_WRITES,
        TEMPLATE_PAYLOADS,
        TEMPLATE_WRITES,
    )
    from ghrah_subject.routing.actions import Action
    from ghrah_subject.template_protocol import ACTIONS as TEMPLATE_ACTIONS
    from ghrah_subject.template_protocol import template_route_path

    def load(path):
        return tomllib.loads((ROOT / path).read_text(encoding="utf-8"))

    assert Action.MEMBER_OPTIONS in TEMPLATE_ACTIONS
    assert set(TEMPLATE_WRITES) == {"template_create", "template_update"}
    assert TEMPLATE_PAYLOADS == {
        "template_create": ["request", "result"],
        "template_update": ["request", "result"],
        "template_get": ["result"],
        "template_archive": ["result"],
        "template_members": ["result"],
        "template_member_options": ["result"],
    }
    assert "project_agent_create" in LARGE_WRITES
    component = load("ghrah-subject/component.toml")["providers"]["subject"]["schemes"]
    service = load("examples/subject-project-v2/services/subject.toml")
    runtime = {item["name"]: item for item in SUBJECT_SCHEMES}
    for name in ("project", "agent-templates"):
        expected = {"contract": runtime[name]["contract"], "actions": runtime[name]["actions"]}
        assert component[name] == expected
        assert service["schemes"][name] == expected
        assert set(TEMPLATE_ACTIONS) <= set(expected["actions"])

    routes = service["observer"]["abilities"]["routes"]
    assert service["observer"]["abilities"]["scheme"] == "project"
    assert service["observer"]["abilities"]["resource"] == "/browser"
    assert routes["project-agent-create"] == {
        "method": "POST",
        "path": "/api/subject/project/project-agent-create",
        "action": "project_agent_create",
        "timeout_ms": 12000,
    }
    for action in TEMPLATE_ACTIONS:
        route = routes[action.replace("_", "-")]
        assert route == {
            "method": "POST",
            "path": template_route_path(action),
            "action": action,
        }
        assert "/api/subject/agent-templates/" in route["path"]
        assert "_" not in route["path"].rsplit("/", 1)[-1]

    for path in (
        "examples/subject-abilities.toml",
        "examples/ghrah/distribution.toml",
        "examples/subject-abilities-v2/distribution.toml",
    ):
        manifest = load(path)
        if path.endswith("/distribution.toml"):
            integration = manifest["integrations"]["observer"]["subject"]
            assert integration["feature"] == "abilities"
            assert integration["binding"] == "project"
            actions = manifest["settings"]["observer"]["rpc_request_actions"]["subject"]
            assert set(actions) == {
                *LARGE_WRITES,
                *TEMPLATE_WRITES,
                Action.ROOM_HUMAN_INPUT_RESPOND.value,
            }
            assert set(actions) <= {route["action"] for route in routes.values()}
        grants = set().union(
            *(
                rule["actions"]
                for rule in load(path)["access"]
                if rule.get("subject") == "observer" and rule["resource"] == "subject"
            )
        )
        # 组件发行版通过 abilities 的路由接入创建，双 Scheme 模板另有显式授权。
        assert set(TEMPLATE_ACTIONS) <= grants, path
        if not path.endswith("/distribution.toml"):
            assert "project_agent_create" in grants
        catalog_grants = set().union(
            *(
                rule["actions"]
                for rule in load(path)["access"]
                if rule.get("subject") == "subject" and rule["resource"] == "core-abilities"
            )
        )
        assert {"catalog_groups", "catalog_list"} <= catalog_grants, path
