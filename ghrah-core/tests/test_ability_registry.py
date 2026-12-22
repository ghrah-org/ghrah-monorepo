"""验证宿主契约、精确成员选路和代次隔离。"""

import asyncio
import hashlib
from dataclasses import replace

import pytest
from ghrah.legacy.ability.host import HostOffer
from ghrah.legacy.ability.registry import AbilityRegistry, ExecutorInstance, Publication
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from test_component_tools import DEFINITION, FIRST, REF, SOURCE, assert_error

ADDRESS = ManagedCallAddress(
    "agent", "instance", None, "branch", "delivery", "turn", 1, 1, 0, "binding"
)


class Echo:
    def __init__(self, *refs):
        self.refs = refs
        self.calls = []

    def describe(self):
        return HostOffer(SOURCE.contract, self.refs)

    async def invoke(self, call):
        self.calls.append(call)
        return {"value": call.ref.package}


def setup_host(registry, namespace):
    raw = DEFINITION.replace(b"namespace: demo", f"namespace: {namespace}".encode())
    ref = replace(REF, package=f"{namespace}.tools")
    instance = ExecutorInstance(namespace, f"{namespace}-domain", 1)
    source = replace(
        SOURCE,
        package=ref.package,
        principal=namespace,
        digest="sha256:" + hashlib.sha256(raw).hexdigest(),
    )
    assert registry.declare(source, raw)
    assert not registry.declare(source, raw)
    assert registry.admit(instance)
    return instance, ref, Echo(ref)


async def test_namespace_and_lifecycle(tmp_path):
    with open_core(tmp_path / "registry.db") as core:
        registry = core.abilities.registry
        assert isinstance(registry, AbilityRegistry)
        assert registry is core.abilities.component_tools
        red, one, first = setup_host(registry, "red")
        blue, two, second = setup_host(registry, "blue")
        with pytest.raises(CoreError, match="不匹配"):
            registry.publish(red, Echo(one, two), expected_revision=0)
        assert not registry.online(one)
        for instance, ref, host in [(red, one, first), (blue, two, second)]:
            assert registry.publish(instance, host, expected_revision=0) == Publication(1, True)
            assert registry.publish(instance, host, expected_revision=1) == Publication(1, False)
            assert registry.resolve(ref).instance == instance
            result = await registry.execute(
                ref, ADDRESS, {"value": "input"}, approval=None, authorize=lambda: None
            )
            assert result == {"value": ref.package}
            assert len(host.calls) == 1 and host.calls[0].address == ADDRESS
        assert registry.withdraw(red)
        assert registry.declares(one) and not registry.online(one)
        assert_error("TOOL_UNAVAILABLE", registry.resolve, one)
        assert registry.online(two)
        next_red = replace(red, domain_id="new", generation=2)
        assert (
            registry.admit(next_red)
            and registry.publish(next_red, first, expected_revision=0).changed
        )
        assert not registry.withdraw(red)
        with pytest.raises(CoreError, match="未获接纳"):
            registry.publish(red, first, expected_revision=1)
        assert registry.resolve(one).instance == next_red


async def test_unauthorized_dispatch_never_enters_host(tmp_path):
    with open_core(tmp_path / "registry.db") as core:
        registry = core.abilities.registry
        registry.declare(SOURCE, DEFINITION)
        registry.admit(FIRST)
        host = Echo(REF)
        registry.publish(FIRST, host, expected_revision=0)

        def deny():
            raise CoreError("ABILITY_DENIED", "权限已撤回")

        with pytest.raises(CoreError, match="权限已撤回"):
            await registry.execute(REF, ADDRESS, {"value": "input"}, approval=None, authorize=deny)
        assert not host.calls


def test_withdraw_during_describe_cannot_republish(tmp_path):
    with open_core(tmp_path / "registry.db") as core:
        registry = core.abilities.registry
        registry.declare(SOURCE, DEFINITION)
        registry.admit(FIRST)

        class RetiringHost(Echo):
            def describe(self):
                registry.withdraw(FIRST)
                return super().describe()

        with pytest.raises(CoreError, match="未获接纳"):
            registry.publish(FIRST, RetiringHost(REF), expected_revision=0)
        assert not registry.online(REF)


def _two_versions(registry):
    registry.declare(SOURCE, DEFINITION)
    raw = DEFINITION.replace(b"0.1.0", b"0.2.0")
    other = replace(REF, version="0.2.0")
    registry.declare(
        replace(SOURCE, version=other.version, digest="sha256:" + hashlib.sha256(raw).hexdigest()),
        raw,
    )
    registry.admit(FIRST)
    return other


async def test_revision_replaces_all_refs_atomically_and_preserves_unaffected_calls(tmp_path):
    with open_core(tmp_path / "registry.db") as core:
        registry = core.abilities.registry
        other = _two_versions(registry)

        class Waiting(Echo):
            async def invoke(self, call):
                self.calls.append(call)
                if len(self.calls) == 2:
                    entered.set()
                await release.wait()
                return {"value": call.tool_call_id}

        entered, release = asyncio.Event(), asyncio.Event()
        host = Waiting(REF, other)
        registry.publish(FIRST, host, expected_revision=0)
        original = registry.resolve(REF)
        tasks = [
            asyncio.create_task(
                registry.execute(
                    ref,
                    ADDRESS,
                    {"value": "input"},
                    approval=None,
                    authorize=lambda: None,
                    tool_call_id=ref.version,
                )
            )
            for ref in host.refs
        ]
        await asyncio.wait_for(entered.wait(), 2)
        host.refs = (REF, REF)
        with pytest.raises(CoreError, match="重复"):
            registry.publish(FIRST, host, expected_revision=1)
        assert registry.revision(FIRST) == 1 and registry.online(other)
        host.refs = (REF,)
        with pytest.raises(CoreError, match="修订"):
            registry.publish(FIRST, host, expected_revision=0)
        assert registry.online(other)
        assert registry.publish(FIRST, host, expected_revision=1) == Publication(2, True)
        assert registry.resolve(REF) is original and not registry.online(other)
        release.set()
        assert await tasks[0] == {"value": REF.version}
        with pytest.raises(CoreError, match="撤回"):
            await tasks[1]
        host.refs = ()
        assert registry.publish(FIRST, host, expected_revision=2) == Publication(3, True)
        assert not registry.online(REF) and registry.admitted(FIRST.principal) == FIRST
        assert registry.publish(FIRST, Echo(REF), expected_revision=3).changed
        assert registry.resolve(REF) is not original


def test_legacy_registration_keeps_incremental_contract(tmp_path):
    with open_core(tmp_path / "registry.db") as core:
        registry = core.abilities.registry
        other = _two_versions(registry)

        async def execute(*args):
            return {"value": "ok"}

        assert registry.register(FIRST, SOURCE.contract, (REF,), execute)
        first = registry.resolve(REF)
        assert registry.register(FIRST, SOURCE.contract, (other,), execute)
        assert registry.online(other) and registry.resolve(REF) is first
        assert not registry.register(FIRST, SOURCE.contract, (REF, other), execute)
        assert registry.revision(FIRST) == 2
