# SPDX-License-Identifier: Apache-2.0
"""在可信宿主入口核验登记契约、兼容调用形状和授权。"""

import ast
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from ghrah_kernel.provider import ProviderFault, ProviderResult
from ghrah_observer_backend.bootstrap import provider_host
from ghrah_observer_backend.bootstrap.validation import declarations
from ghrah_observer_backend.entity.registry_dto import (
    AdmitOutputDTO,
    ReadyOutputDTO,
    RegisterOutputDTO,
    WithdrawOutputDTO,
)
from ghrah_observer_backend.publication import publish_ui
from ghrah_observer_backend.routing.actions import Action
from ghrah_observer_backend.routing.routes import ROUTES, index
from registry_fixture import ADMIN, Registry, publisher

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "ghrah-observer-backend/component.toml"
SERVICE = COMPONENT.with_name("observer.toml")
APP = publisher("app", "d")
ADMISSION = {"service": "app", "domain_id": "d", "generation": 1}
ROUTE = {"method": "POST", "path": "/api/save", "action": "begin"}
UPLOAD = {"append": "append", "finish": "finish", "abort": "abort", "max_bytes": 10}
DESC = {"component": "app", "node": "node", "module": "app.js", "routes": [ROUTE], "target": "/app"}


def test_legacy_recipe_service_matches_backend():
    legacy = ROOT / "examples/subject-project-v2/services/observer.toml"
    assert legacy.read_bytes() == SERVICE.read_bytes()


def test_declared_actions_and_facades():
    schemes = declarations(COMPONENT, SERVICE)
    assert schemes == declarations() == declarations(service=SERVICE)
    assert {a for spec in schemes for a in spec["actions"]} == set(Action) == ROUTES.keys()
    specs = tuple(ROUTES.values())
    with pytest.raises(TypeError):
        ROUTES[Action.READY] = specs[0]
    for wrong in [
        specs[:-1],
        (*specs, specs[0]),
        (replace(specs[0], handler=specs[1].handler), *specs[1:]),
    ]:
        with pytest.raises(ValueError):
            index(wrong)


@pytest.mark.parametrize(
    "source,old,new",
    [
        (COMPONENT, '"ready", ', ""),
        (COMPONENT, '"register"', '"register", "register"'),
        (COMPONENT, 'scheme = "observer"', 'scheme = "lifecycle"'),
        (COMPONENT, "registry/v1", "registry/v2"),
        (SERVICE, 'id = "observer"', 'id = "unrelated"'),
        (SERVICE, '"register"', '"ready"'),
        (SERVICE, '"admit",', '"admit", "register",'),
        (SERVICE, "ghrah_observer_backend", "missing"),
    ],
)
def test_declaration_drift(tmp_path, source, old, new):
    file = tmp_path / source.name
    with pytest.raises(FileNotFoundError):
        declarations(file)
    file.write_text(source.read_text().replace(old, new))
    with pytest.raises(ValueError, match=source.name):
        declarations(file, SERVICE) if source == COMPONENT else declarations(COMPONENT, file)


def test_registry_layers_do_not_depend_on_runtime():
    root = COMPONENT.parent / "src/ghrah_observer_backend"
    for layer in ("entity", "service", "routing"):
        for file in (root / layer).rglob("*.py"):
            for node in ast.walk(ast.parse(file.read_text())):
                if isinstance(node, ast.ImportFrom):
                    if node.level:
                        assert (node.module or "").split(".")[0] not in {
                            "bootstrap",
                            "adapters",
                            "registry",
                        } or node.module == "facades.registry"
                        continue
                    modules = [node.module]
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                else:
                    continue
                for name in modules:
                    assert name.split(".")[0] not in {
                        "ghrah_kernel",
                        "aiohttp",
                        "os",
                        "pathlib",
                        "ghrah_observer_backend",
                    }, file


async def test_open_requires_correct_root_scheme_and_grant(tmp_path):
    registry = Registry(None, {"app": tmp_path})
    root = replace(APP, provider_object_id="root")
    opened = registry.host.open_registry(root, "/")
    assert opened["actions"] == ["register"] and opened["provider_object_id"] == "registry"
    registry.identities.grant.assert_called_once_with(APP.principal, "system", "observer")
    for ctx, path in ((APP, "/"), (root, "/extra"), (replace(root, scheme_id="lifecycle"), "/")):
        with pytest.raises(ProviderFault) as error:
            registry.host.open_registry(ctx, path)
        assert error.value.code == "NOT_FOUND"
    registry.identities.grant.return_value = {"allowed_actions": ["other"]}
    with pytest.raises(ProviderFault) as error:
        registry.host.open_registry(root, "/")
    assert error.value.code == "ACCESS_DENIED"


@pytest.mark.parametrize(
    "ctx,action,data,code",
    [
        (ADMIN, "ready", {"anything": 0}, "INVALID_ARGUMENT"),
        (ADMIN, "ready", None, "INVALID_ARGUMENT"),
        (replace(ADMIN, principal="other"), "ready", {}, "ACCESS_DENIED"),
        (replace(ADMIN, provider_object_id="registry"), "admit", ADMISSION, "ACCESS_DENIED"),
        (replace(APP, scheme_id="lifecycle"), "register", DESC, "ACCESS_DENIED"),
        (replace(APP, provider_object_id="root"), "register", DESC, "ACCESS_DENIED"),
        (publisher("other", "d"), "register", DESC, "ACCESS_DENIED"),
        (publisher("app", "other"), "register", DESC | {"generation": 1}, "ACCESS_DENIED"),
        (ADMIN, "admit", ADMISSION | {"generation": True}, "INVALID_ARGUMENT"),
        (ADMIN, "admit", ADMISSION | {"domain_id": " "}, "INVALID_ARGUMENT"),
        (ADMIN, "withdraw", {"service": "app", "domain_id": "d"}, "INVALID_ARGUMENT"),
        (ADMIN, "withdraw", ADMISSION | {"generation": 0}, "INVALID_ARGUMENT"),
        (APP, "register", DESC | {"generation": None}, "INVALID_ARGUMENT"),
        (APP, "register", DESC | {"generation": True}, "INVALID_ARGUMENT"),
        (APP, "register", DESC | {"generation": 1, "slots": []}, "ACCESS_DENIED"),
        (APP, "register", DESC | {"generation": 1, "slots": ["a", "a"]}, "INVALID_ARGUMENT"),
        (APP, "register", DESC | {"generation": 1, "principal": "other"}, "INVALID_ARGUMENT"),
        (APP, "register", DESC, "ACCESS_DENIED"),
    ],
)
async def test_invalid_or_unauthorized_before_io(tmp_path, ctx, action, data, code):
    registry = Registry(AsyncMock(), {"app": tmp_path}, descriptions={"app": DESC})
    registry.artifacts.inspect = AsyncMock()
    await registry.admit_managed("app", "d", 1)
    with pytest.raises(ProviderFault) as error:
        await registry.host.invoke(ctx, action, data)
    assert (error.value.code, error.value.effect) == (code, "NO_EFFECT")
    registry.artifacts.inspect.assert_not_awaited()
    registry.caller.open_receipt.assert_not_awaited()
    assert registry.catalog().revision == 0


@pytest.mark.parametrize(
    "change,code",
    [
        ({"timeout_ms": 1500}, "ACCESS_DENIED"),
        ({"timeout_ms": True}, "INVALID_ARGUMENT"),
        ({"upload": UPLOAD | {"requires_upload_token": None}}, "INVALID_ARGUMENT"),
        ({"upload": UPLOAD | {"requires_upload_token": 0}}, "INVALID_ARGUMENT"),
        ({"upload": UPLOAD | {"unknown": 1}}, "INVALID_ARGUMENT"),
        ({"upload": UPLOAD | {"abort": "begin"}}, "INVALID_ARGUMENT"),
        ({"upload": UPLOAD | {"max_bytes": True}}, "INVALID_ARGUMENT"),
        ({"upload": UPLOAD, "request_body_bytes": 12}, "INVALID_ARGUMENT"),
        ({"action": ""}, "INVALID_ARGUMENT"),
        ({"method": "post"}, "INVALID_ARGUMENT"),
        ({"path": "/api/../bad"}, "INVALID_ARGUMENT"),
    ],
)
async def test_nested_fields(tmp_path, change, code):
    registry = Registry(AsyncMock(), {"app": tmp_path}, descriptions={"app": DESC})
    await registry.admit_managed("app", "d", 1)
    with pytest.raises(ProviderFault) as error:
        await registry.publish(APP, DESC | {"routes": [ROUTE | change], "generation": 1})
    assert error.value.code == code
    registry.caller.open_receipt.assert_not_awaited()


async def test_wire_results_and_manager_legacy_shape(tmp_path):
    (tmp_path / "app.js").touch()
    ui = {k: v for k, v in DESC.items() if k != "target"} | {"routes": []}
    registry = Registry(None, {"app": tmp_path})
    invoke = registry.host.invoke
    assert await invoke(ADMIN, "ready", {}) == ProviderResult(
        {"observer_url": "http://test"}, "NO_EFFECT"
    )
    identity = {"agent_id": "a", "project_id": "p", "instance_id": "i", "domain_id": "d"}
    admission = identity | {"service": "app", "config_revision": None}
    assert await invoke(ADMIN, "admit", admission) == ProviderResult(
        {"admitted": True}, "EFFECT_OCCURRED"
    )
    assert await invoke(ADMIN, "admit", admission | {"config_revision": 1}) == ProviderResult(
        {"admitted": False}, "NO_EFFECT"
    )
    assert await invoke(APP, "register", ui) == ProviderResult(
        {"registered": True}, "EFFECT_OCCURRED"
    )
    with pytest.raises(ProviderFault) as error:
        await invoke(APP, "register", ui)
    assert error.value.code == "CONFLICT"
    assert await invoke(ADMIN, "withdraw", identity) == ProviderResult(
        {"withdrawn": True}, "EFFECT_OCCURRED"
    )
    assert await invoke(ADMIN, "withdraw", identity) == ProviderResult(
        {"withdrawn": False}, "NO_EFFECT"
    )
    registry = Registry(None, {"app": tmp_path}, descriptions={"app": ui})
    await registry.admit_managed("app", "d", 1)
    for changed, effect in [(True, "EFFECT_OCCURRED"), (False, "NO_EFFECT")]:
        assert await registry.host.invoke(
            APP, "register", ui | {"generation": 1}
        ) == ProviderResult({"registered": True, "changed": changed}, effect)


@pytest.mark.parametrize("changed", ["false", 0, 1, None])
@pytest.mark.parametrize(
    "ctx,action,data",
    [
        (ADMIN, "admit", ADMISSION),
        (ADMIN, "withdraw", ADMISSION),
        (APP, "register", DESC),
        (APP, "register", DESC | {"generation": 1}),
    ],
)
async def test_invalid_change_is_never_interpreted_as_effect(
    tmp_path, monkeypatch, changed, ctx, action, data
):
    registry = Registry(None, {"app": tmp_path})
    operation = AsyncMock(return_value=changed)
    monkeypatch.setattr(registry.registrations, action, operation)
    with pytest.raises(ProviderFault) as error:
        await registry.host.invoke(ctx, action, data)
    assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", "UNKNOWN")
    operation.assert_awaited_once()


@pytest.mark.parametrize(
    "action,data,output,effect",
    [
        ("ready", {}, ReadyOutputDTO(42, "NO_EFFECT"), "NO_EFFECT"),
        ("ready", {}, ReadyOutputDTO("", "NO_EFFECT"), "NO_EFFECT"),
        ("ready", {}, ReadyOutputDTO("http://test", "EFFECT_OCCURRED"), "NO_EFFECT"),
        ("admit", ADMISSION, AdmitOutputDTO(True, "NO_EFFECT"), "UNKNOWN"),
        ("admit", ADMISSION, AdmitOutputDTO(1, "EFFECT_OCCURRED"), "EFFECT_OCCURRED"),
        ("withdraw", ADMISSION, WithdrawOutputDTO(False, "bad"), "UNKNOWN"),
        ("withdraw", ADMISSION, AdmitOutputDTO(True, "EFFECT_OCCURRED"), "UNKNOWN"),
        ("register", DESC, RegisterOutputDTO(True, True, "EFFECT_OCCURRED"), "EFFECT_OCCURRED"),
        ("register", DESC, RegisterOutputDTO(False, None, "NO_EFFECT"), "UNKNOWN"),
        (
            "register",
            DESC | {"generation": 1},
            RegisterOutputDTO(True, None, "NO_EFFECT"),
            "UNKNOWN",
        ),
        ("register", DESC | {"generation": 1}, RegisterOutputDTO(True, 0, "NO_EFFECT"), "UNKNOWN"),
    ],
)
async def test_invalid_facade_result_never_reaches_wire(
    tmp_path, monkeypatch, action, data, output, effect
):
    registry = Registry(None, {"app": tmp_path})
    spec = replace(ROUTES[action], handler=AsyncMock(return_value=output))
    monkeypatch.setattr(provider_host, "ROUTES", {action: spec})
    with pytest.raises(ProviderFault) as error:
        await registry.host.invoke(APP if action == "register" else ADMIN, action, data)
    assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", effect)


@pytest.mark.parametrize("repeat,effect", [(False, "EFFECT_OCCURRED"), (True, "NO_EFFECT")])
async def test_projection_failure_preserves_committed_admission(
    tmp_path, monkeypatch, repeat, effect
):
    registry = Registry(None, {"app": tmp_path})
    if repeat:
        assert await registry.admit("app", "d")

    def broken_projection(_result):
        raise TypeError("private")

    with monkeypatch.context() as patch:
        patch.setattr(provider_host, "asdict", broken_projection)
        with pytest.raises(ProviderFault) as error:
            await registry.host.invoke(ADMIN, "admit", {"service": "app", "domain_id": "d"})
    assert (error.value.code, error.value.effect) == ("INTERNAL_ERROR", effect)
    assert "private" not in str(error.value)
    assert not await registry.admit("app", "d")


async def test_publish_ui_preserves_evidence_on_close_error():
    caller = AsyncMock()
    caller.open_receipt.return_value = {"domain_id": "d", "handle_id": "h"}
    caller.close.side_effect = OSError("private")
    caller.call.return_value = {"registered": True, "changed": False}
    config = {"observer_publication": {"path": "/observer", "descriptor": DESC}}
    args = {"observer_domain": "d", "generation": 1}
    assert await publish_ui(caller, config, args) == ProviderResult(
        caller.call.return_value, "NO_EFFECT"
    )
    with pytest.raises(ProviderFault) as error:
        await publish_ui(caller, config, args | {"observer_domain": "other"})
    assert error.value.code == "PROVIDER_UNAVAILABLE"
    caller.call.assert_awaited_once_with("h", "register", DESC | {"generation": 1})
    assert caller.close.await_count == 2


@pytest.mark.parametrize(
    "mode",
    [
        "empty",
        "standalone",
        "bad-roots",
        "no-root",
        "service",
        "bad-service",
        "missing",
        "denied",
        "conflict",
    ],
)
async def test_startup_checks_before_listen(tmp_path, monkeypatch, mode):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import Mock

    from aiohttp import ClientSession
    from ghrah_observer_backend.bootstrap import lifecycle

    for filename in ("index.html", "style.css", "app.js", "vue.js"):
        (tmp_path / filename).touch()
    config = {
        "identities": {},
        "web_root": tmp_path,
        "asset_roots": {},
        "service_id": "observer",
        "administrator": ADMIN.principal,
    }
    identities = Mock()
    identities.grant.return_value = {"allowed_actions": []}
    monkeypatch.setattr(lifecycle.StaticIdentityConfig, "from_dict", lambda _: identities)

    @asynccontextmanager
    async def worker(**kwargs):
        yield SimpleNamespace(configuration=config, caller=None, endpoint=None, enrollment=None)

    monkeypatch.setattr(lifecycle, "connect_worker", worker)
    if mode == "service":
        config["service_declaration"] = str(SERVICE)
    if mode in ("standalone", "no-root"):
        del config["asset_roots"]
        config["desktop_applications"] = {}
    if mode not in ("empty", "service", "standalone"):
        listen = Mock()
        monkeypatch.setattr(lifecycle.web, "TCPSite", listen)
        if mode == "bad-roots":
            config["asset_roots"] = []
        elif mode == "no-root":
            config["observer_publications"] = {"app": DESC}
        elif mode == "bad-service":
            config["service_declaration"] = str(tmp_path / "missing.toml")
        elif mode == "missing":
            monkeypatch.setattr(
                lifecycle, "declarations", lambda: declarations(tmp_path / "absent.toml")
            )
        else:
            config["asset_roots"] = {"app": tmp_path}
            descriptor = DESC if mode == "denied" else DESC | {"routes": [ROUTE, ROUTE]}
            config["observer_publications"] = {"app": descriptor}
        with pytest.raises((ValueError, FileNotFoundError)):
            await lifecycle.run()
        listen.assert_not_called()
        return

    async def serve(provider):
        provider.bound["lifecycle"] = {"name": "lifecycle"}
        result = await provider.invoke_handler(ADMIN, "ready", {})
        async with (
            ClientSession() as session,
            session.get(result.value["observer_url"] + "/observer/directory") as response,
        ):
            snapshot = await response.json()
            assert snapshot == {
                "schema": 1,
                "epoch": UUID(snapshot["epoch"]).hex,
                "revision": 0,
                "nodes": [],
            }

    monkeypatch.setattr(lifecycle.Provider, "serve", serve)
    await lifecycle.run()
