"""受托定义的命名边界、版本固定、实例接纳与旧域失效。"""

from dataclasses import asdict, replace
from hashlib import sha256

import pytest
from ghrah.executor_registry import ExecutorRegistry
from ghrah.host_artifacts import executor_publishers
from ghrah.legacy.ability.package.definition import parse_definition
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from test_component_tools import DEFINITION, REF, SOURCE, assert_error

_CONTRACT = "test.tools/v1"
_PATH = "/scheme/test/tools"
_CONTEXT = ProviderContext(
    Subject("ghrah", "tools", "service").ref, "session", "domain", None, "scheme", "service"
)
_INSTANCE = {"service": "tools", "domain_id": "domain", "generation": 1}
_SCOPE = {"namespaces": ["demo"], "packages": ["ghrah.extra", "ghrah.core"]}


class _Kernel:
    def __init__(self):
        self.domain = "domain"

    async def open_receipt(self, path, actions):
        assert (path, actions) == (_PATH, ["execute"])
        return {"domain_id": self.domain, "contract": _CONTRACT, "handle_id": "target"}

    async def close(self, handle):
        assert handle == "target"


def _adapter(core, kernel=None, *, scope=None, service="tools"):
    config = {
        "executors": {
            service: {
                "path": _PATH,
                "contract": _CONTRACT,
                "delegation": _SCOPE if scope is None else scope,
            }
        }
    }
    return ExecutorRegistry(kernel, core.abilities.registry, executor_publishers(config))


def _payload(namespace="demo", name="tools", **operation):
    raw = DEFINITION.decode().replace("namespace: demo", f"namespace: {namespace}")
    parsed = parse_definition(raw.replace("name: tools", f"name: {name}"), source="test")
    member = parsed.to_members()[0].to_wire()
    member["data"].update(operation)
    return {
        "contract": _CONTRACT,
        "definition": {
            "format": parsed.format,
            "schema_version": "2",
            "title": parsed.title,
            "description": parsed.description,
            "identity": parsed.identity.model_dump(),
            "members": [member],
        },
    }


def _offer(*refs, revision=0):
    return {
        "contract": _CONTRACT,
        "expected_revision": revision,
        "refs": [asdict(ref) for ref in refs],
    }


@pytest.mark.parametrize(
    "scope",
    [
        {},
        {"namespaces": ["ghrah"]},
        {"namespaces": ["mcp"]},
        {"namespaces": ["demo.*"]},
        {"packages": ["mcp.test"]},
        {"packages": ["ghrah"]},
        {"packages": ["demo.tools", "demo.tools"]},
        {"packages": "demo.tools"},
        {"namespaces": ["demo"], "turn_completion": True},
        {"namespaces": ["demo"], "effects": {"demo.tools": ["fs:write"]}},
    ],
)
def test_scope_must_be_explicit_and_cannot_delegate_shared_namespaces(tmp_path, scope):
    with open_core(tmp_path / "core.db") as core:
        with pytest.raises(CoreError) as error:
            _adapter(core, scope=scope)
        assert error.value.code == "INVALID_ARGUMENT"


async def test_definition_and_implementation_have_distinct_checks(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        kernel = _Kernel()
        adapter = _adapter(core, kernel)
        registry = core.abilities.registry
        payload = _payload()
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, payload)
        assert adapter.lifecycle("admit_executor", _INSTANCE)
        assert await adapter.register(_CONTEXT, _offer()) == {"revision": 0, "changed": False}
        with pytest.raises(CoreError, match="尚未核验"):
            await adapter.register(_CONTEXT, _offer(REF))
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, {**payload, "contract": "wrong"})
        for forged in (
            {"principal": _CONTEXT.principal},
            {"path": "/tmp/ability.yaml"},
            {"generation": 1},
            {"readonly": ["echo"]},
            {"digest": SOURCE.digest},
        ):
            assert_error("INVALID_ARGUMENT", adapter.declare, _CONTEXT, {**payload, **forged})
        receipt = adapter.declare(_CONTEXT, payload)
        assert receipt["changed"] and receipt["digest"].startswith("sha256:")
        assert (receipt["package"], receipt["version"]) == (REF.package, REF.version)
        assert registry.declares(REF) and not registry.online(REF)
        assert registry.revision(registry.admitted(_CONTEXT.principal)) == 0
        assert await adapter.register(_CONTEXT, _offer(REF)) == {"revision": 1, "changed": True}
        route = registry.resolve(REF)
        payload["definition"] = dict(reversed(payload["definition"].items()))
        assert adapter.declare(_CONTEXT, payload) == {**receipt, "changed": False}
        assert_error(
            "ABILITY_VERSION_CONFLICT", adapter.declare, _CONTEXT, _payload(title="changed")
        )
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, _payload("demox"))
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, _payload("ghrah", "core"))
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, _payload("ghrah", "extras"))
        extra = ToolRef("ghrah.extra", REF.version, REF.member)
        assert adapter.declare(_CONTEXT, _payload("ghrah", "extra"))["changed"]
        assert not registry.online(extra)
        assert registry.resolve(REF) is route
        assert (await adapter.register(_CONTEXT, _offer(REF, extra, revision=1)))["revision"] == 2
        assert registry.resolve(REF) is route
        assert registry.online(extra)

        kernel.domain = "successor"
        next_context = replace(_CONTEXT, caller_domain_id=kernel.domain)
        replacement = {**_INSTANCE, "generation": 2, "domain_id": kernel.domain}
        assert adapter.lifecycle("admit_executor", replacement)
        assert not registry.online(REF) and not registry.online(extra)
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, _payload("demo", "late"))
        with pytest.raises(CoreError, match="未获接纳"):
            await adapter.register(_CONTEXT, _offer(REF))
        with pytest.raises(CoreError, match="尚未核验"):
            await adapter.register(next_context, _offer(REF))
        assert adapter.declare(next_context, payload) == {**receipt, "changed": False}
        with pytest.raises(CoreError, match="尚未核验"):
            await adapter.register(next_context, _offer(REF, extra))
        assert not registry.online(REF)
        await adapter.register(next_context, _offer(REF))
        assert not adapter.lifecycle("withdraw_executor", _INSTANCE)
        assert registry.resolve(REF).instance.generation == 2
        assert adapter.lifecycle("withdraw_executor", replacement)
        assert_error("ACCESS_DENIED", adapter.declare, next_context, payload)


def test_no_path_loading_or_implicit_effect_authority(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        adapter = _adapter(core)
        adapter.lifecycle("admit_executor", _INSTANCE)
        for options in (
            {"effects": ["agent:turn_completion"]},
            {"effects": ["fs:write", "fs:write"]},
            {"effects": [""]},
            {"permissions": {"require_hitl": True}},
            {"expose": False},
        ):
            assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, _payload(**options))
        for change in ({"ability_type": "kernel"}, {"type": "skill"}, {"type": "mcp"}):
            payload = _payload()
            payload["definition"]["members"][0].update(change)
            assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, payload)
        assert_error("INVALID_ARGUMENT", adapter.declare, _CONTEXT, _payload(path="/tmp/entry.py"))
        assert_error(
            "INVALID_ARGUMENT",
            adapter.declare,
            _CONTEXT,
            {"contract": _CONTRACT, "definition": "/tmp/ability.yaml"},
        )
        assert_error(
            "TOOL_PAYLOAD_TOO_LARGE", adapter.declare, _CONTEXT, _payload(title="a" * 65536)
        )
        invalid = _payload(
            output_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"value": {"type": "unknown"}},
            }
        )
        assert_error("INVALID_ARGUMENT", adapter.declare, _CONTEXT, invalid)
        assert not core.abilities.catalog.has_member(REF)
        assert not core.abilities.registry.versions()


def test_preinstalled_executor_has_no_declaration_right(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        path = tmp_path / "ability.yaml"
        path.write_bytes(DEFINITION)
        package = {
            "package": REF.package,
            "version": REF.version,
            "definition": str(path),
            "digest": "sha256:" + sha256(DEFINITION).hexdigest(),
            "readonly": [REF.member],
        }
        adapter = ExecutorRegistry(
            None,
            core.abilities.registry,
            {"tools": {"path": _PATH, "contract": _CONTRACT, "packages": [package]}},
        )
        assert adapter.lifecycle("admit_executor", _INSTANCE)
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, _payload("demo", "other"))
        assert core.abilities.registry.declares(REF)
        assert_error(
            "ACCESS_DENIED",
            core.abilities.registry.configure_host,
            _CONTEXT.principal,
            _CONTRACT,
            False,
            None,
        )


async def test_effect_gate_is_pinned_to_host_and_immutable_version(tmp_path):
    database = tmp_path / "core.db"
    owner = _CONTEXT.principal
    package = {"package": REF.package, "version": REF.version}
    data = _payload(effects=["notes:write"])
    second = replace(REF, version="0.2.0")
    newer = _payload(effects=["notes:write"])
    newer["definition"]["identity"]["version"] = second.version
    member = newer["definition"]["members"][0]
    member["version"] = second.version
    member["data"]["path"] = member["data"]["path"].replace(REF.version, second.version)

    async def execute(*args):
        pytest.fail("未经许可派发执行")

    async def plan(*args):
        pytest.fail("未经许可发起试算")

    with open_core(database) as core:
        adapter = _adapter(core)
        registry = core.abilities.registry
        adapter.lifecycle("admit_executor", _INSTANCE)
        adapter.declare(_CONTEXT, data)
        adapter.declare(_CONTEXT, newer)
        instance = registry.admitted(owner)
        assert registry.request_kind(REF) == "operation_request"
        assert registry.effectful(REF) and not registry.permitted(REF)
        with pytest.raises(CoreError, match="计划入口"):
            registry.register(instance, _CONTRACT, (REF,), execute)
        registry.register(instance, _CONTRACT, (REF, second), execute, plan)
        with pytest.raises(CoreError, match="没有执行器"):
            await registry.plan(REF, None, {})
        with pytest.raises(CoreError, match="没有执行器"):
            await registry.execute(REF, None, {}, approval=None, authorize=lambda: None)
        configure = registry.configure_host
        assert_error("INVALID_ARGUMENT", configure, owner, _CONTRACT, 1, package)
        assert_error("INVALID_ARGUMENT", configure, owner, _CONTRACT, True, {})
        assert_error("ACCESS_DENIED", configure, "other", _CONTRACT, True, package)
        assert_error("ACCESS_DENIED", configure, owner, "wrong", True, package)
        assert_error(
            "ACCESS_DENIED", configure, owner, _CONTRACT, True, {**package, "version": "2.0.0"}
        )
        assert configure(owner, _CONTRACT, True, package)
        assert not configure(owner, _CONTRACT, True, package)
        assert registry.online(REF) and not registry.online(second)
        assert configure(owner, _CONTRACT, False, None)
        assert not registry.online(REF)
    with open_core(database) as core:
        adapter = _adapter(core)
        registry = core.abilities.registry
        adapter.lifecycle("admit_executor", _INSTANCE)
        adapter.declare(_CONTEXT, data)
        adapter.declare(_CONTEXT, newer)
        assert not registry.permitted(REF)
        assert registry.configure_host(owner, _CONTRACT, True, None)
        assert registry.permitted(REF) and not registry.permitted(second)
        assert not registry.online(REF)
        assert registry.configure_host(owner, _CONTRACT, False, package)
        assert not registry.permitted(REF)


def test_restart_rechecks_scope_source_digest_and_preserves_grants(tmp_path):
    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("agent"),)) as core:
        adapter = _adapter(core)
        adapter.lifecycle("admit_executor", _INSTANCE)
        receipt = adapter.declare(_CONTEXT, _payload())
        agent = core.agents.create("Agent", "agent").agent_id
        assert core.abilities.grant(agent, REF)
    with open_core(database) as core:
        adapter = _adapter(core, scope={"packages": ["demo.other"]})
        adapter.lifecycle("admit_executor", _INSTANCE)
        assert_error("ACCESS_DENIED", adapter.declare, _CONTEXT, _payload())
        assert not core.abilities.registry.declares(REF)
    with open_core(database) as core:
        adapter = _adapter(core, service="other")
        adapter.lifecycle("admit_executor", {**_INSTANCE, "service": "other"})
        other = replace(_CONTEXT, principal=Subject("ghrah", "other", "service").ref)
        assert_error("ABILITY_VERSION_CONFLICT", adapter.declare, other, _payload())
        assert not core.abilities.registry.declares(REF)
    with open_core(database) as core:
        adapter = _adapter(core)
        adapter.lifecycle("admit_executor", _INSTANCE)
        assert_error(
            "ABILITY_VERSION_CONFLICT", adapter.declare, _CONTEXT, _payload(title="changed")
        )
        assert adapter.declare(_CONTEXT, _payload()) == receipt
        assert core.abilities.explain(agent, REF).allowed
        assert not core.abilities.registry.online(REF)
