"""真实管理宿主的执行器装配。仅替换 Kernel 传输，保留目录、路由和服务。"""

import asyncio
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from ghrah.bootstrap.application import CoreApplication
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import DirectPlan
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.service.executor import ExecutorService
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.provider import ProviderFault

CONTRACT = "demo/v1"
INSTANCE = {"service": "tools", "domain_id": "domain", "generation": 1}
TOOLS = ProviderContext(
    Subject("ghrah", "tools", "service").ref, "session", "domain", None, "ability", "ability"
)
ADMIN = replace(TOOLS, principal="admin")
REF = ToolRef("demo.tools", "0.1.0", "echo")
ADDRESS = ManagedCallAddress(
    "agent", "instance", None, "branch", "delivery", "turn", 1, 1, 0, "binding"
)
QUERY = {"contract": CONTRACT, "query": "publication"}


def _declare(*, effects=(), namespace="demo"):
    schema = {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }
    identity = {"namespace": namespace, "name": "tools", "version": REF.version}
    data = {
        "title": "Echo",
        "description": "Echo a value.",
        "input_schema": schema,
        "output_schema": schema,
        "tags": [],
        "effects": list(effects),
        "permissions": {},
        "resources": {},
        "expose": True,
        "execution": {
            "mode": "request",
            "timeout_ms": 1000,
            "cancellation": "cooperative",
            "on_revoke": "drain",
            "retry": "never",
        },
        "path": f"{namespace}/tools/{REF.version}/operations/echo.py",
    }
    return {
        "contract": CONTRACT,
        "definition": {
            "format": "ghrah.ability-definition",
            "schema_version": "2",
            "title": "Demo",
            "description": "Demo tools.",
            "identity": identity,
            "members": [
                {
                    **identity,
                    "member": f"{namespace}.tools.echo",
                    "type": "operation",
                    "ability_type": "external",
                    "data": data,
                }
            ],
        },
    }


def _publish(revision, *refs):
    return {
        "contract": CONTRACT,
        "expected_revision": revision,
        "refs": [asdict(ref) for ref in refs],
    }


class _Kernel:
    def __init__(self):
        self.opened = []
        self.closed = []
        self.invoked = []
        self.on_open = None
        self.evidence = "PROVIDER_REPORTED_NO_EFFECT"

    async def open_receipt(self, path, *, actions):
        self.opened.append((path, actions))
        if self.on_open:
            await self.on_open()
        return {"domain_id": "domain", "contract": CONTRACT, "handle_id": "port"}

    async def invoke(self, handle, action, payload):
        self.invoked.append((handle, action, payload))
        return "invocation"

    async def wait(self, invocation):
        _, action, payload = self.invoked[-1]
        value = (
            {"decision": "ALLOW", "plan_id": "direct"} if action == "plan" else payload["arguments"]
        )
        return SimpleNamespace(
            value=value, delivery_status="DELIVERED", effect_evidence=self.evidence, error=None
        )

    async def close(self, handle):
        self.closed.append(handle)


@pytest.fixture
async def system(tmp_path):
    kernel = _Kernel()
    config = {
        "data_dir": str(tmp_path),
        "service_id": "core",
        "administrator": "admin",
        "identities": {
            "subjects": [],
            "groups": [],
            "namespaces": [],
            "scopes": [],
            "access": [],
            "grant_lifetime": {"mode": "instance"},
        },
        "executors": {
            "tools": {
                "path": "/tools",
                "contract": CONTRACT,
                "delegation": {"namespaces": ["demo"]},
            }
        },
    }
    with open_core(tmp_path / "core.db") as core:
        async with asyncio.TaskGroup() as tasks:
            app = CoreApplication(
                worker=SimpleNamespace(caller=kernel),
                client=None,
                tasks=tasks,
                core=core,
                config=config,
                publish_action="publish",
            )
            try:
                yield app, core.abilities.registry, kernel
            finally:
                await app.scheduler.close()
                app.abilities.close()


async def test_host_uses_one_executor_service_and_one_live_catalog(system):
    app, registry, kernel = system
    invoke = app.host.invoke
    service = app.executor_service
    assert isinstance(service, ExecutorService)
    catalog = service._catalog
    with (
        patch.object(service, "lifecycle", wraps=service.lifecycle) as lifecycle,
        patch.object(service, "declare", wraps=service.declare) as declare,
        patch.object(service, "register", wraps=service.register) as register,
        patch.object(catalog, "declare", wraps=catalog.declare) as definitions,
        patch.object(registry, "publish", wraps=registry.publish) as publish,
        patch.object(service._runtime, "invoke", wraps=service._runtime.invoke) as calls,
    ):
        with pytest.raises(ProviderFault) as denied:
            await invoke(TOOLS, "admit_executor", INSTANCE)
        assert denied.value.code == "ACCESS_DENIED"
        lifecycle.assert_not_called()
        assert (await invoke(ADMIN, "admit_executor", INSTANCE)).value == {"changed": True}
        receipt = await invoke(TOOLS, "declare_ability", _declare())
        assert (
            receipt.reported_effect == "EFFECT_OCCURRED" and receipt.value["package"] == REF.package
        )
        assert registry.declares(REF) and not registry.online(REF)
        assert (await invoke(TOOLS, "register_executor", _publish(0, REF))).value == {
            "changed": True,
            "revision": 1,
        }
        assert (await invoke(TOOLS, "register_executor", QUERY)).value == {
            "revision": 1,
            "refs": [asdict(REF)],
        }
        assert await registry.execute(
            REF, ADDRESS, {"value": "ok"}, approval=None, authorize=lambda: None
        ) == {"value": "ok"}
        assert kernel.invoked == [
            (
                "port",
                "execute",
                {"address": ADDRESS.wire(), "ref": asdict(REF), "arguments": {"value": "ok"}},
            )
        ]
        assert kernel.closed == ["port", "invocation", "port"]
        assert (await invoke(ADMIN, "withdraw_executor", INSTANCE)).value == {"changed": True}
        assert not registry.online(REF)
        assert lifecycle.call_count == 2 and register.await_count == 2
        declare.assert_called_once()
        definitions.assert_called_once()
        publish.assert_called_once()
        calls.assert_awaited_once()


async def test_publication_replay_rollback_and_empty_replacement(system):
    app, registry, kernel = system
    invoke = app.host.invoke
    await invoke(ADMIN, "admit_executor", INSTANCE)
    await invoke(TOOLS, "declare_ability", _declare())

    async def register(args):
        return (await invoke(TOOLS, "register_executor", args)).value

    incremental = {"contract": CONTRACT, "refs": [asdict(REF)]}
    assert await register(incremental) == {"changed": True}
    with pytest.raises(ProviderFault) as missing:
        await register(QUERY)
    assert missing.value.code == "STALE_REFERENCE"
    assert await register(_publish(1, REF)) == {"revision": 2, "changed": True}
    route = registry.resolve(REF)
    assert await register(_publish(1, REF)) == {"revision": 2, "changed": False}
    for args, code in (
        (incremental, "ACCESS_DENIED"),
        (_publish(1), "STALE_REFERENCE"),
        (_publish(0, REF), "STALE_REFERENCE"),
        (_publish(2, REF, REF), "INVALID_ARGUMENT"),
    ):
        with pytest.raises(ProviderFault) as error:
            await register(args)
        assert error.value.code == code
        assert registry.resolve(REF) is route
        assert await register(QUERY) == {"revision": 2, "refs": [asdict(REF)]}
    count = len(kernel.opened)
    assert await register(_publish(2)) == {"revision": 3, "changed": True}
    assert await register(_publish(2)) == {"revision": 3, "changed": False}
    assert await register(QUERY) == {"revision": 3, "refs": []}
    assert not registry.online(REF) and len(kernel.opened) == count


async def test_delegated_request_uses_plan_and_checks_revocation_after_open(system):
    app, registry, kernel = system
    invoke = app.host.invoke
    await invoke(ADMIN, "admit_executor", INSTANCE)
    await invoke(TOOLS, "declare_ability", _declare(effects=["notes:write"]))
    await invoke(TOOLS, "register_executor", _publish(0, REF))
    assert kernel.opened == [("/tools", ["execute", "plan"])]
    package = {"package": REF.package, "version": REF.version}
    registry.configure_host(TOOLS.principal, CONTRACT, True, package)
    args = {"value": "ok"}
    assert await registry.plan(REF, ADDRESS, args) == {"decision": "ALLOW", "plan_id": "direct"}

    async def execute():
        return await registry.execute(
            REF, ADDRESS, args, approval=DirectPlan("direct"), authorize=lambda: None
        )

    kernel.evidence = "PROVIDER_REPORTED_EFFECT"
    assert await execute() == args
    assert kernel.invoked[-1][2] == {
        "ref": asdict(REF),
        "address": ADDRESS.wire(),
        "arguments": args,
        "direct_plan": "direct",
    }

    async def revoke():
        registry.configure_host(TOOLS.principal, CONTRACT, False, package)

    kernel.on_open = revoke
    with pytest.raises(CoreError) as error:
        await execute()
    assert error.value.code == "TOOL_EFFECT_UNKNOWN"
    assert len(kernel.invoked) == 2 and kernel.closed[-1] == "port"


async def test_late_probe_cannot_publish_into_a_reaccepted_generation(system):
    """旧探测回执即使仍指向同域，也不得借用下一代的接纳。"""
    app, registry, kernel = system
    invoke = app.host.invoke
    await invoke(ADMIN, "admit_executor", INSTANCE)
    await invoke(TOOLS, "declare_ability", _declare())

    async def rotate():
        kernel.on_open = None
        await invoke(ADMIN, "withdraw_executor", INSTANCE)
        await invoke(ADMIN, "admit_executor", {**INSTANCE, "generation": 2})
        assert not (await invoke(TOOLS, "declare_ability", _declare())).value["changed"]

    kernel.on_open = rotate
    with pytest.raises(ProviderFault) as stale:
        await invoke(TOOLS, "register_executor", _publish(0, REF))
    assert stale.value.code == "ACCESS_DENIED"
    assert kernel.closed == ["port"] and not registry.online(REF)
    assert (await invoke(TOOLS, "register_executor", QUERY)).value == {"revision": 0, "refs": []}
    await invoke(TOOLS, "register_executor", _publish(0, REF))
    assert not (await invoke(ADMIN, "withdraw_executor", INSTANCE)).value["changed"]
    assert registry.resolve(REF).instance.generation == 2


async def test_bad_declaration_or_identity_cannot_modify_publication(system):
    """声明数据没有配置权限，域、主体和契约必须同时匹配。"""
    app, registry, kernel = system
    invoke = app.host.invoke
    with pytest.raises(ProviderFault) as denied:
        await invoke(TOOLS, "declare_ability", _declare())
    assert denied.value.code == "ACCESS_DENIED"
    await invoke(ADMIN, "admit_executor", INSTANCE)
    await invoke(TOOLS, "declare_ability", _declare())
    await invoke(TOOLS, "register_executor", _publish(0, REF))
    original = registry.resolve(REF)
    for ctx, action, args, code in (
        (TOOLS, "declare_ability", _declare(namespace="foreign"), "ACCESS_DENIED"),
        (TOOLS, "declare_ability", {**_declare(), "path": "/foreign"}, "INVALID_ARGUMENT"),
        (TOOLS, "register_executor", {**_publish(1), "contract": "foreign"}, "ACCESS_DENIED"),
        (
            replace(TOOLS, caller_domain_id="foreign"),
            "register_executor",
            _publish(1),
            "ACCESS_DENIED",
        ),
        (ADMIN, "register_executor", QUERY, "ACCESS_DENIED"),
    ):
        with pytest.raises(ProviderFault) as error:
            await invoke(ctx, action, args)
        assert error.value.code == code
        assert registry.resolve(REF) is original
        assert (await invoke(TOOLS, "register_executor", QUERY)).value == {
            "revision": 1,
            "refs": [asdict(REF)],
        }
    assert len(kernel.opened) == 1
