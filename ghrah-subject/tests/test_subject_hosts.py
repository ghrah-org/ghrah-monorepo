"""Subject 组合发布与 Core 实例登记的边界，传输故障在 Kernel 调用处模拟。"""

import asyncio
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from ghrah.executor_registry import ACTION, EXECUTE, PLAN, ExecutorRegistry
from ghrah.host_artifacts import executor_publishers
from ghrah.legacy.ability.host import HostOffer
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.workspace_publication import TARGET, workspace_definitions
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_subject import __file__ as subject_file
from ghrah_subject.ability_hosts import CONTRACT, REGISTRY, HostRegistration, SubjectHosts
from ghrah_subject.workspace_ability import READS, SHELL
from ghrah_subject.workspace_tools import workspace_hosts
from subject_notes_fixture import FIRST, NotesHost
from test_workspace_host import Kernel

_ROOT = Path(subject_file).parent / "ability_packages"
_SOURCE = {
    "path": TARGET,
    "contract": CONTRACT,
    "artifact_root": str(_ROOT),
    "allowed_packages": ["ghrah.fs", "ghrah.shell"],
}
_ADDRESS = ManagedCallAddress(
    "agent", "instance", None, "branch", "delivery", "turn", 1, 1, 0, "binding"
)


def _publishers(**changes):
    return executor_publishers({"executors": {"subject": {**_SOURCE, **changes}}})


def _context(service, domain):
    return ProviderContext(
        Subject("ghrah", service, "service").ref, "session", domain, None, "scheme", "service"
    )


class _Caller:
    def __init__(self, core):
        self.queries = 0
        self.failure = None
        self.context = _context("core", "core-1")
        self.connect(core)

    def connect(self, core):
        self.adapter = ExecutorRegistry(Kernel(), core.abilities.registry, _publishers())
        self.adapter.lifecycle(
            "admit_executor",
            {
                "service": "subject",
                "domain_id": "domain",
                "generation": 1,
            },
        )

    async def open_receipt(self, path, actions):
        assert path == REGISTRY and actions == [ACTION]
        return {"domain_id": self.context.caller_domain_id, "handle_id": "handle"}

    async def call(self, handle, action, args):
        assert action == ACTION
        self.queries += "query" in args
        if self.failure == "before":
            raise OSError("发送失败")
        result = await self.adapter.register(_context("subject", "domain"), args)
        if self.failure == "after":
            raise TimeoutError("回执丢失")
        return result

    async def close(self, handle):
        pass


class _Reader:
    def __init__(self, *refs):
        self.refs = refs
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    def describe(self):
        return HostOffer(CONTRACT, self.refs)

    async def invoke(self, call):
        self.entered.set()
        await self.release.wait()
        return call.ref.member


async def _invoke(hosts, context, ref, action=EXECUTE):
    args = {"ref": asdict(ref), "address": _ADDRESS.wire(), "arguments": {}}
    return (await hosts.invoke(context, action, args)).value


def test_publisher_scope_and_legacy_definitions():
    assert _publishers() == workspace_definitions("subject", _ROOT)
    with pytest.raises(CoreError, match="装配授权"):
        _publishers(allowed_packages=["ghrah.fs"])
    for invalid in (
        {"packages": []},
        {"artifact_root": "."},
        {"allowed_packages": []},
        {"allowed_packages": ["ghrah.fs"] * 2},
    ):
        with pytest.raises(CoreError):
            _publishers(**invalid)


async def test_rejected_registration_does_not_replace_workspace_or_shell(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        caller = _Caller(core)
        hosts = workspace_hosts(caller, None, None, "core")
        registry = core.abilities.registry
        await hosts.publish()
        retained = {ref: registry.resolve(ref) for ref in (*READS, SHELL)}
        with pytest.raises(CoreError, match="一个宿主"):
            await hosts.register(HostRegistration(_Reader(READS[0])))
        with pytest.raises(CoreError, match="契约"):
            HostRegistration(_Reader()).members("foreign")
        with pytest.raises(CoreError, match="核定的宿主"):
            await hosts.register(HostRegistration(NotesHost()))
        assert (await hosts.publish()).value == {"changed": False, "revision": 1}
        assert all(registry.resolve(ref) is route for ref, route in retained.items())
        assert not registry.online(FIRST)
        for context, contract in (
            (_context("subject", "other"), CONTRACT),
            (_context("subject", "domain"), "other"),
        ):
            with pytest.raises(CoreError) as denied:
                await caller.adapter.register(
                    context, {"contract": contract, "query": "publication"}
                )
            assert denied.value.code == "ACCESS_DENIED"


async def test_updates_keep_other_calls_and_retire_removed_routes(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        registry = core.abilities.registry
        caller = _Caller(core)
        hosts = SubjectHosts(caller, "core", CONTRACT)
        first, second = READS[:2]
        a, b = HostRegistration(_Reader(first)), HostRegistration(_Reader(second))
        await hosts.publish()
        results = await asyncio.gather(hosts.register(a), hosts.register(b))
        assert sorted(result.value["revision"] for result in results) == [1, 2]
        with pytest.raises(CoreError, match="重复登记"):
            await hosts.register(HostRegistration(a.host))
        with pytest.raises(CoreError, match="动作许可"):
            await _invoke(hosts, caller.context, first, PLAN)
        retained = registry.resolve(first)
        pending = asyncio.create_task(_invoke(hosts, caller.context, first))
        stale = asyncio.create_task(_invoke(hosts, caller.context, second))
        for item in (a, b):
            await asyncio.wait_for(item.host.entered.wait(), 2)
        b.host.refs = ()
        await hosts.update(b)
        assert not registry.online(second)
        b.host.refs = (second,)
        await hosts.update(b)
        assert registry.resolve(first) is retained
        for item in (a, b):
            item.host.release.set()
        assert await pending == first.member
        with pytest.raises(CoreError, match="执行期间"):
            await stale
        await asyncio.gather(hosts.withdraw(a), hosts.withdraw(b))
        assert not registry.online(first) and not registry.online(second)
        with pytest.raises(CoreError, match="已撤回"):
            await hosts.update(a)


async def test_missing_receipt_reconciles_before_a_different_change(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        caller = _Caller(core)
        registry = core.abilities.registry
        hosts = SubjectHosts(caller, "core", CONTRACT)
        first, second, third = READS[:3]
        item = HostRegistration(_Reader(first))
        await hosts.register(item)
        assert not registry.online(first)
        await hosts.publish()
        caller.failure = "after"
        item.host.refs = (first, second)
        with pytest.raises(TimeoutError):
            await hosts.update(item)
        assert registry.online(second)
        with pytest.raises(CoreError, match="未发布"):
            await _invoke(hosts, caller.context, second)
        caller.failure = None
        other = HostRegistration(_Reader(third))
        assert (await hosts.register(other)).value == {"changed": True, "revision": 3}
        assert caller.queries == 1 and not registry.online(second)
        assert registry.online(first) and registry.online(third)
        caller.failure = "before"
        with pytest.raises(OSError):
            await hosts.withdraw(item)
        with pytest.raises(CoreError, match="已撤回"):
            await _invoke(hosts, caller.context, first)
        caller.failure = None
        await hosts.publish()
        assert caller.queries == 2 and not registry.online(first) and registry.online(third)


async def test_new_core_domain_needs_republication(tmp_path):
    with open_core(tmp_path / "old.db") as old, open_core(tmp_path / "new.db") as new:
        caller = _Caller(old)
        previous = caller.context
        ref = READS[0]
        reader = _Reader(ref)
        reader.release.set()
        hosts = SubjectHosts(caller, "core", CONTRACT, (HostRegistration(reader),))
        await hosts.publish()
        assert await _invoke(hosts, previous, ref) == ref.member
        caller.context = replace(previous, caller_domain_id="core-2")
        caller.connect(new)
        assert not new.abilities.registry.online(ref)
        with pytest.raises(CoreError, match="Core 实例"):
            await _invoke(hosts, caller.context, ref)
        assert (await hosts.publish()).value == {"revision": 1, "changed": True}
        with pytest.raises(CoreError, match="Core 实例"):
            await _invoke(hosts, previous, ref)
        assert await _invoke(hosts, caller.context, ref) == ref.member


async def test_mismatched_publication_cannot_be_overwritten_after_lost_reply(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        caller = _Caller(core)
        first, second, third = READS[:3]
        hosts = SubjectHosts(caller, "core", CONTRACT, (HostRegistration(_Reader(first)),))
        await hosts.publish()
        caller.failure = "before"
        with pytest.raises(OSError):
            await hosts.register(HostRegistration(_Reader(second)))
        caller.failure = None
        payload = {"contract": CONTRACT, "expected_revision": 1, "refs": [asdict(third)]}
        context = _context("subject", "domain")
        assert (await caller.adapter.register(context, payload))["revision"] == 2
        assert await caller.adapter.register(context, payload) == {"revision": 2, "changed": False}
        with pytest.raises(CoreError, match="上次提交不符"):
            await hosts.publish()
        assert core.abilities.registry.online(third)
        assert not core.abilities.registry.online(first)
