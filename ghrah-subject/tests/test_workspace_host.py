"""本机目录绑定、文件授权和跨域发布的失效边界。"""

import asyncio
from dataclasses import asdict, replace
from pathlib import Path
from time import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from ghrah.executor_registry import ExecutorRegistry
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan, DirectPlan
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.workspace_publication import workspace_definitions
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.provider import ProviderFault
from ghrah_subject import __file__ as subject_file
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.workspace_ability import CONTRACT, READS, REQUEST_WRITE, SHELL, WRITE
from ghrah_subject.workspace_effects import WorkspaceEffects
from ghrah_subject.workspace_host import WorkspaceHost
from ghrah_subject.workspace_runs import WorkspaceRuns
from ghrah_subject.workspaces import Workspaces


def test_scope_and_pending_plan_do_not_follow_a_path(tmp_path):
    root = tmp_path / "shared"
    root.mkdir()
    with open_database(tmp_path / "db/subject.db") as db:
        projects = Projects(db)
        mounts = Workspaces(db)
        runs = WorkspaceRuns(mounts)
        effects = WorkspaceEffects(runs)
        arguments = {"file_path": "result", "content": "ok"}

        def setup(key):
            project = projects.create("caller", request_id=key, name=key).value["project_id"]
            mount = mounts.attach(
                "caller",
                project_id=project,
                request_id="first",
                name=key,
                path=str(root),
                expected_revision=0,
            ).value
            agent = {"project_id": project, "agent_id": uuid4().hex}
            runs.configure(
                **agent,
                override=None,
                read_roots=[str(root)],
                write_roots=[str(root)],
                expected_revision=1,
            )
            identity = {**agent, "instance_id": uuid4().hex}
            effects.prepare("core", **identity)
            plan = effects.file_write_plan("core", **identity, arguments=arguments).value
            return identity, mount["workspace_id"], plan["plan_id"]

        first, one, first_plan = setup("first")
        second, two, second_plan = setup("second")
        assert one != two and first_plan != second_plan

        def write(identity, plan_id):
            return effects.file_write_execute(
                "core",
                **identity,
                arguments=arguments,
                plan_id=plan_id,
                expires_at=int(time()) + 60,
            )

        with pytest.raises(ProviderFault) as mismatch:
            write(second, first_plan)
        assert (mismatch.value.code, mismatch.value.effect) == (
            "WORKSPACE_PLAN_CHANGED",
            "NO_EFFECT",
        )
        scope = {"project_id": first["project_id"], "workspace_id": one}
        mounts.update(**scope, expected_revision=2, name="只读", read_only=True)
        assert runs.scope("core", **first).write == ()
        with pytest.raises(ProviderFault) as denied:
            write(first, first_plan)
        assert (denied.value.code, denied.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
        assert not (root / "result").exists()
        mounts.detach(**scope, expected_revision=3, replacement_id=None)
        replacement = mounts.attach(
            "caller",
            project_id=first["project_id"],
            request_id="new",
            expected_revision=4,
            name="新挂载",
            path=str(root),
        ).value
        assert replacement["workspace_id"] != one
        saved = runs.get(project_id=first["project_id"], agent_id=first["agent_id"])
        assert saved["read_roots"] == saved["write_roots"] == []
        with pytest.raises(SubjectError, match="挂载不可用"):
            runs.scope("core", **first)
        assert write(second, second_plan).reported_effect == "EFFECT_OCCURRED"
        assert (root / "result").read_text() == "ok"
        root.rename(tmp_path / "original")
        root.mkdir()
        with pytest.raises(SubjectError, match="挂载不可用"):
            runs.scope("core", **second)


async def test_file_plan_and_cursor_follow_current_access_only(tmp_path):
    """无关挂载改名后管理端须刷新，原写入计划和读取游标仍可用。"""
    with open_database(tmp_path / "db/subject.db") as db:
        project = Projects(db).create("caller", request_id="p", name="项目").value["project_id"]
        mounts = Workspaces(db)
        runs = WorkspaceRuns(mounts)
        effects = WorkspaceEffects(runs)
        root, other = tmp_path / "reports", tmp_path / "other"
        for number, path in enumerate((root, other)):
            path.mkdir()
            mount = mounts.attach(
                "caller",
                project_id=project,
                request_id=path.name,
                expected_revision=number,
                name=path.name,
                path=str(path),
            ).value
        report = root / "report"
        report.write_text("one\ntwo\n")
        agent = {"project_id": project, "agent_id": uuid4().hex}
        identity = {**agent, "instance_id": uuid4().hex}

        def configure(number, writable):
            return runs.configure(
                **agent,
                expected_revision=number,
                override=None,
                read_roots=[str(root)],
                write_roots=[str(root)] if writable else [],
            ).value["revision"]

        number = configure(2, True)
        effects.prepare("core", **identity)
        query = {"file_path": "report", "limit": 1}
        page = {"member": "read_file", "paged": True, **identity}
        first = await effects.read_file_page("core", **page, arguments=query)
        args = {"file_path": "report", "content": "updated"}
        plan = effects.file_write_ruling("core", **identity, arguments=args)["plan"]

        def execute():
            return effects.file_write_execute(
                "core",
                **identity,
                arguments=args,
                plan_id=plan["plan_id"],
                expires_at=int(time()) + 60,
            )

        renamed = mounts.update(
            project_id=project,
            workspace_id=mount["workspace_id"],
            expected_revision=number,
            name="备用目录",
        ).value
        with pytest.raises(SubjectError) as stale:
            configure(number, False)
        assert stale.value.code == "REVISION_CONFLICT"
        assert effects.file_write_ruling("core", **identity, arguments=args)["plan"] == plan
        next_page = await effects.read_file_page(
            "core", **page, arguments={**query, "cursor": first["next_cursor"]}
        )
        assert next_page["content"] == "2: two"

        revoked = configure(renamed["revision"], False)
        with pytest.raises(ProviderFault) as denied:
            execute()
        assert (denied.value.code, denied.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
        assert report.read_text() == "one\ntwo\n"
        # 仅验证宿主的计划一致性。已经由 Core 结束的调用不会自动恢复。
        configure(revoked, True)
        assert execute().reported_effect == "EFFECT_OCCURRED"
        assert report.read_text() == "updated"


class Kernel:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.domain = "domain"
        self.disconnected = False

    async def open_receipt(self, path, actions):
        return {"domain_id": self.domain, "contract": CONTRACT, "handle_id": "handle"}

    async def close(self, handle):
        pass

    async def invoke(self, handle, action, payload):
        self.entered.set()
        return "invocation"

    async def wait(self, invocation):
        if self.disconnected:
            raise OSError("模拟派发后失联")
        await self.release.wait()
        return SimpleNamespace(
            delivery_status="DELIVERED",
            effect_evidence="PROVIDER_REPORTED_NO_EFFECT",
            error=None,
            value={},
        )


async def test_workspace_publication_replaces_only_changed_refs(tmp_path):
    root = Path(subject_file).parent / "ability_packages"
    definitions = workspace_definitions("subject", root)
    kernel = Kernel()
    context = ProviderContext(
        Subject("ghrah", "subject", "service").ref,
        "session",
        kernel.domain,
        None,
        "scheme",
        "service",
    )
    instance = {"service": "subject", "domain_id": kernel.domain, "generation": 1}
    with open_core(tmp_path / "core.db") as core:
        registry = core.abilities.registry
        adapter = ExecutorRegistry(kernel, registry, definitions)
        assert adapter.lifecycle("admit_executor", instance)
        offer = WorkspaceHost(None, None).describe()
        assert set(offer.refs) == {*READS, WRITE, REQUEST_WRITE}
        refs = [asdict(ref) for ref in (*offer.refs, SHELL)]
        initial = {"contract": offer.contract, "refs": refs, "expected_revision": 0}
        with pytest.raises(CoreError, match="未获接纳"):
            await adapter.register(replace(context, caller_domain_id="foreign"), initial)
        assert await adapter.register(context, initial) == {"revision": 1, "changed": True}
        assert await adapter.register(context, initial) == {"revision": 1, "changed": False}
        kept = registry.resolve(READS[0])
        address = ManagedCallAddress(
            "agent", "instance", None, "branch", "delivery", "turn", 1, 1, 0, "binding"
        )
        pending = asyncio.create_task(
            registry.execute(READS[1], address, {}, approval=None, authorize=lambda: None)
        )
        await asyncio.wait_for(kernel.entered.wait(), 2)
        update = {**initial, "refs": refs[:1], "expected_revision": 1}
        assert await adapter.register(context, update) == {"revision": 2, "changed": True}
        kernel.release.set()
        with pytest.raises(CoreError) as late:
            await pending
        assert late.value.code == "TOOL_UNAVAILABLE"
        assert registry.resolve(READS[0]) is kept
        assert not registry.online(WRITE)
        with pytest.raises(CoreError, match="修订"):
            await adapter.register(context, initial)
        assert kept.host.describe().refs == READS[:1]
        with pytest.raises(CoreError, match="增量"):
            await adapter.register(context, {"contract": CONTRACT, "refs": refs})
        kernel.domain = "other"
        with pytest.raises(CoreError, match="实例或契约"):
            await adapter.register(context, {**initial, "expected_revision": 2})
        assert await adapter.register(context, {**initial, "refs": [], "expected_revision": 2}) == {
            "revision": 3,
            "changed": True,
        }
        assert not registry.online(READS[0])
        assert adapter.lifecycle("withdraw_executor", instance)
        with pytest.raises(CoreError, match="未获接纳"):
            await adapter.register(context, initial)

        successor = {**instance, "domain_id": kernel.domain, "generation": 2}
        assert adapter.lifecycle("admit_executor", successor)
        new_context = replace(context, caller_domain_id=kernel.domain)
        assert await adapter.register(new_context, initial) == {"revision": 1, "changed": True}
        assert not adapter.lifecycle("withdraw_executor", instance)
        assert registry.resolve(WRITE).instance.generation == 2
        kernel.disconnected = True
        for ref, approval, code in (
            (READS[0], None, "TOOL_UNAVAILABLE"),
            (WRITE, ApprovedPlan("a" * 64, int(time()) + 60), "TOOL_EFFECT_UNKNOWN"),
        ):
            with pytest.raises(CoreError) as failure:
                await registry.execute(ref, address, {}, approval=approval, authorize=lambda: None)
            assert failure.value.code == code


def test_workspace_manifest_cannot_claim_another_package_or_escape(tmp_path):
    (tmp_path / "ability.yaml").write_text("placeholder")
    for name, path in (("ghrah.core", "ability.yaml"), ("ghrah.fs", "../ability.yaml")):
        (tmp_path / "host.toml").write_text(
            f'[[packages]]\npackage="{name}"\nversion="0.1.0"\ndefinition="{path}"\nreadonly=["read_file"]'
        )
        with pytest.raises(CoreError, match="未获装配授权"):
            workspace_definitions("subject", tmp_path)


def test_direct_create_is_bound_to_current_mount_and_absent_target(tmp_path):
    """新建计划不能覆盖并发写入、跨项目使用或在挂载撤权后生效。"""
    root = tmp_path / "shared"
    root.mkdir()
    with open_database(tmp_path / "db/subject.db") as db:
        projects = Projects(db)
        mounts = Workspaces(db)
        runs = WorkspaceRuns(mounts)
        effects = WorkspaceEffects(runs)

        def setup(key):
            project = projects.create("caller", request_id=key, name=key).value["project_id"]
            mount = mounts.attach(
                "caller",
                project_id=project,
                request_id="attach",
                expected_revision=0,
                name=key,
                path=str(root),
            ).value
            assert not mount["direct_create"]
            agent = {"project_id": project, "agent_id": uuid4().hex}
            runs.configure(
                **agent,
                expected_revision=1,
                override=None,
                read_roots=[str(root)],
                write_roots=[str(root)],
            )
            identity = {**agent, "instance_id": uuid4().hex}
            effects.prepare("core", **identity)
            return identity, {
                "project_id": project,
                "workspace_id": mount["workspace_id"],
                "name": key,
            }

        first, scope = setup("first")
        second, _ = setup("second")
        mounts.update(**scope, expected_revision=2, direct_create=True)
        args = {"file_path": "report", "content": "new"}
        allow = effects.file_write_ruling("core", **first, arguments=args)
        assert allow["decision"] == "ALLOW"
        assert effects.file_write_ruling("core", **second, arguments=args)["decision"] == "DENY"
        assert (
            effects.file_write_ruling(
                "core", **first, arguments={**args, "file_path": "new/report"}
            )["decision"]
            == "DENY"
        )
        assert not (root / "new").exists()

        def reject(identity):
            with pytest.raises(ProviderFault) as exc:
                effects.file_create_direct(
                    "core", **identity, arguments=args, plan=DirectPlan(allow["plan_id"])
                )
            assert (exc.value.code, exc.value.effect) == ("WORKSPACE_PLAN_CHANGED", "NO_EFFECT")

        reject(second)
        target = root / "report"
        target.write_text("other")
        reject(first)
        assert target.read_text() == "other"
        args["file_path"] = "another"
        allow = effects.file_write_ruling("core", **first, arguments=args)
        mounts.update(**scope, expected_revision=3, direct_create=False)
        reject(first)
        assert not (root / "another").exists()
