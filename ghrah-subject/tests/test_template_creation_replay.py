"""用保存下来的原始列值验证模板重放、跨库中断和归档交错。"""

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from creation_fixture import CreationFixture, creation_dispatcher
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.core import Core, open_core
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.adapters.kernel.core_agents import KernelCoreAgents
from ghrah_subject.agent_deletion import AgentDeletions
from ghrah_subject.entity.creation import CoreReceipt, CreationError
from ghrah_subject.projects import Projects
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.serialization import encode
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.validation import PAGE_BYTES
from ghrah_subject.workspaces import Workspaces
from template_fixture import TemplateFixture

_SAMPLE = Path(__file__).with_name("fixtures") / "template_creation_v15.json"
_PROJECT = "1" * 32
_TEMPLATE = "2" * 32
_AGENT = {
    "project_id": _PROJECT,
    "template_id": _TEMPLATE,
    "template_revision": 1,
    "name": "作者",
    "request_id": "a",
    "description": "",
}


def _seed(path: Path) -> dict:
    """恢复历史记录，原始 JSON 列与首次回执不能由当前编码器重算。"""
    sample = json.loads(_SAMPLE.read_text(encoding="utf-8"))
    with open_database(path) as db:
        db.execute(
            "INSERT INTO projects (project_id,name,description) VALUES (?, '项目', '')", (_PROJECT,)
        )
        db.execute(
            """INSERT INTO requests (principal,action,request_id,arguments,result)
               VALUES (:principal,:action,:request_id,:arguments,:result)""",
            sample["requests"],
        )
        db.executemany(
            """INSERT INTO agent_templates (
                template_id,revision,is_latest,format,metadata,model,prompt,context_policy,
                available_members,permission_request,path_request,reference_count,
                created_at,updated_at,archived_at
            ) VALUES (
                :template_id,:revision,:is_latest,:format,:metadata,:model,:prompt,:context_policy,
                :available_members,:permission_request,:path_request,:reference_count,
                :created_at,:updated_at,:archived_at
            )""",
            sample["agent_templates"],
        )
        db.execute(
            """INSERT INTO agent_creations
               (principal,request_id,input,core_request_id,payload,agent_id)
               VALUES (:principal,:request_id,:input,:core_request_id,:payload,:agent_id)""",
            sample["agent_creations"],
        )
    return sample


def _management(core: Core) -> AgentManagement:
    return AgentManagement(core, AbilityLibrary(core, None, core_tools))


@contextmanager
def _protocol(db: sqlite3.Connection, directory: Path) -> Iterator[ProjectProtocol]:
    protocol = ProjectProtocol(
        db,
        data_dir=directory,
        dispatcher=creation_dispatcher(db, None),
        agent_management=(None, "core", {"path": "", "token": ""}),
    )
    try:
        yield protocol
    finally:
        protocol.appearance.close()
        protocol.attachments.close()


def _counts(db: sqlite3.Connection, core: Core) -> tuple[int, int, int]:
    """统计两个库的实际提交行，退役后的身份也计入。"""
    return (
        db.execute("SELECT count(*) FROM agent_creations").fetchone()[0],
        core.agents._db.execute("SELECT count(*) FROM agent_creations").fetchone()[0],
        db.execute("SELECT count(*) FROM project_agents").fetchone()[0],
    )


def test_template_replays_original_columns_after_revision(tmp_path: Path) -> None:
    """最新修订已变，旧版本空值仍可读，重放不覆盖原始 JSON。"""
    path = tmp_path / "subject.db"
    sample = _seed(path)
    with open_database(path) as db:
        templates = TemplateFixture(db)
        assert templates.get(template_id=_TEMPLATE)["prompt"]["system_prompt"] == "第二版"
        old = templates.get(template_id=_TEMPLATE, revision=1)
        assert not old["is_latest"]
        assert old["available_members"][0]["version"] == "0.1.0"
        assert old["path_request"][0]["deny"]
        assert old["permission_request"]["auto_approve"] == ["sample"]
        assert old["model"]["model_overrides"] == {"temperature": 0.28}
        result = templates.create("observer", request_id="t", config=sample["config"])
        assert not result.changed and result.value["is_latest"]
        assert result.value == json.loads(sample["requests"]["result"])
        with pytest.raises(SubjectError) as conflict:
            templates.create("observer", request_id="t", config={**sample["config"], "prompt": {}})
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        assert dict(db.execute("SELECT * FROM requests").fetchone()) == sample["requests"]
        raw = db.execute("SELECT * FROM agent_templates ORDER BY revision").fetchall()
        assert [dict(row) for row in raw] == sample["agent_templates"]


@pytest.mark.parametrize("stage", ["prepared", "committed", "registered", "deleted"])
async def test_reopen_creation_at_each_commit(
    tmp_path: Path, stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """四种落盘状态均从原键恢复，已删除的身份不得重新创建。"""
    subject_path, core_path = tmp_path / "subject.db", tmp_path / "core.db"
    sample = _seed(subject_path)
    frozen = sample["agent_creations"]
    payload = json.loads(frozen["payload"])
    original = None
    with open_database(subject_path) as db, open_core(core_path) as core:
        store = CreationFixture(db)
        if stage != "prepared":
            receipt, changed = _management(core).create(SUBJECT_PRINCIPAL, **payload)
            assert changed
            original = receipt["agent_id"]
        if stage in {"registered", "deleted"}:
            store.prepare("observer", **_AGENT, abilities=None)
            assert store.finish(frozen["core_request_id"], original).changed
        if stage == "deleted":

            async def retire(action: str, args: dict) -> dict:
                assert action == "agent_retire"
                return {"changed": core.agents.retire(**args)}

            stop = AsyncMock(return_value={"desired_state": "stopped", "instance_id": None})
            deletion = AgentDeletions(db, store, Workspaces(db), retire, stop)
            await deletion.delete(
                project_id=_PROJECT, agent_id=original, expected_revision=0, confirm=True
            )
            stop.assert_awaited_once_with("stop", _PROJECT, original)

    with open_database(subject_path) as db, open_core(core_path) as core:
        assert _counts(db, core) == (
            1,
            int(stage != "prepared"),
            int(stage in {"registered", "deleted"}),
        )
        store = CreationFixture(db)
        with pytest.raises(SubjectError) as conflict:
            store.prepare("observer", **_AGENT, abilities=[])
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        dispatches = []

        async def remote(self, ctx, intent, before_send):
            before_send()
            arguments = encode(intent.payload)
            assert arguments == payload
            receipt, created = _management(core).create(SUBJECT_PRINCIPAL, **arguments)
            dispatches.append(created)
            return CoreReceipt(
                receipt["request_id"],
                receipt["agent_id"],
                "EFFECT_OCCURRED" if created else "NO_EFFECT",
            )

        monkeypatch.setattr(KernelCoreAgents, "create", remote)
        context = SimpleNamespace(principal="observer", invocation_id=None, deadline=None)
        with _protocol(db, tmp_path) as protocol:
            # 六字段模板引用和四字段精确引用应命中同一意图。
            first = await protocol.invoke(
                "/browser",
                context,
                "project_agent_create",
                {**_AGENT, "abilities": sample["config"]["available_members"]},
            )
            again = await protocol.invoke(
                "/browser",
                context,
                "project_agent_create",
                {**_AGENT, "abilities": payload["abilities"]},
            )
        assert first.changed == (stage in {"prepared", "committed"})
        assert not again.changed and again.value == first.value
        assert dispatches == ([stage == "prepared"] if first.changed else [])
        existing = first.value["agent_id"]
        if original:
            assert existing == original
        current = store.get(project_id=_PROJECT, agent_id=existing)
        assert current["template_revision"] == 1
        assert current.get("deletion_state") == ("deleted" if stage == "deleted" else None)
        assert core.agents.retirement_state(existing) == (
            "retired" if stage == "deleted" else "live"
        )
        assert _counts(db, core) == (1, 1, 1)
        assert dict(db.execute("SELECT * FROM agent_creations").fetchone()) == {
            **frozen,
            "agent_id": existing,
        }


async def test_archived_template_prevents_dispatch_of_unsent_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模板归档后拒绝新意图，旧号保留待确认且不派发。"""
    path = tmp_path / "subject.db"
    sample = _seed(path)
    with open_database(path) as db:
        TemplateFixture(db).archive(template_id=_TEMPLATE, expected_revision=2)
    with (
        open_database(path) as db,
        open_core(tmp_path / "core.db") as core,
        _protocol(db, tmp_path) as protocol,
    ):
        context = SimpleNamespace(principal="observer", invocation_id=None, deadline=None)
        remote = AsyncMock(side_effect=AssertionError("已归档的意图不能派发"))
        monkeypatch.setattr(KernelCoreAgents, "create", remote)
        with pytest.raises(SubjectError) as rejected:
            await protocol.invoke(
                "/browser", context, "project_agent_create", {**_AGENT, "request_id": "new"}
            )
        assert rejected.value.code == "TEMPLATE_ARCHIVED"
        remote.assert_not_awaited()
        assert _counts(db, core) == (1, 0, 0)
        with pytest.raises(ProviderFault) as pending:
            await protocol.invoke("/browser", context, "project_agent_create", dict(_AGENT))
        assert pending.value.code == "CREATION_PENDING" and pending.value.effect == "NO_EFFECT"
        remote.assert_not_awaited()
        assert _counts(db, core) == (1, 0, 0)
        assert (
            dict(db.execute("SELECT * FROM agent_creations").fetchone())
            == sample["agent_creations"]
        )


async def test_project_archived_after_core_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用事件精确暂停真实 Core 提交后的回执，验证归档允许原回执登记但阻止启动。"""
    with (
        open_database(tmp_path / "subject.db") as db,
        open_core(tmp_path / "core.db") as core,
        _protocol(db, tmp_path) as protocol,
    ):
        context = SimpleNamespace(principal="observer", invocation_id=None, deadline=None)
        project = Projects(db).create("observer", request_id="p", name="项目").value
        config = json.loads(_SAMPLE.read_text(encoding="utf-8"))["config"]
        config.pop("context_policy")
        config["path_request"][0]["deny"] = False
        template = TemplateFixture(db).create("observer", request_id="t", config=config).value
        scope = {"project_id": project["project_id"]}
        request = {**_AGENT, **scope, "template_id": template["template_id"]}
        api = _management(core)
        committed, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def remote(self, ctx, intent, before_send):
            before_send()
            payload = encode(intent.payload)
            assert not db.in_transaction
            receipt, created = api.create(SUBJECT_PRINCIPAL, **payload)
            calls.append((payload["request_id"], receipt["agent_id"], created))
            committed.set()
            await release.wait()
            return CoreReceipt(
                receipt["request_id"],
                receipt["agent_id"],
                "EFFECT_OCCURRED" if created else "NO_EFFECT",
            )

        monkeypatch.setattr(KernelCoreAgents, "create", remote)

        async def create():
            return await protocol.invoke("/browser", context, "project_agent_create", request)

        async with asyncio.timeout(5):
            async with asyncio.TaskGroup() as group:
                task = group.create_task(create())
                await committed.wait()
                assert _counts(db, core) == (1, 1, 0)
                frozen = db.execute("SELECT * FROM agent_creations").fetchone()
                assert frozen["request_id"] == "a" and frozen["agent_id"] is None
                agent_id = core.agents._db.execute(
                    "SELECT agent_id FROM agent_creations WHERE principal=? AND request_id=?",
                    (SUBJECT_PRINCIPAL, frozen["core_request_id"]),
                ).fetchone()[0]
                assert calls == [(frozen["core_request_id"], agent_id, True)]
                archived = await protocol.invoke(
                    "/browser", context, "project_archive", {**scope, "expected_revision": 0}
                )
                assert archived.changed
                release.set()
            result = task.result()
            assert result.changed and _counts(db, core) == (1, 1, 1)
            assert result.value["agent_id"] == agent_id and not result.value["archived"]
            with pytest.raises(SubjectError) as archived_error:
                CreationFixture(db).startup_policy(scope["project_id"], agent_id)
            assert archived_error.value.code == "PROJECT_ARCHIVED"
            assert not (await create()).changed and len(calls) == 1


def test_registered_agent_reference_and_effective_config(tmp_path: Path) -> None:
    """独立核对正常创建后的修订引用数、模板申请和实例实际配置。"""
    with (
        open_database(tmp_path / "subject.db") as db,
        open_core(tmp_path / "core.db") as core,
    ):
        project = Projects(db).create("observer", request_id="p", name="项目").value
        config = json.loads(_SAMPLE.read_text(encoding="utf-8"))["config"]
        templates = TemplateFixture(db)
        template = templates.create("observer", request_id="t", config=config).value
        request = {
            **_AGENT,
            "project_id": project["project_id"],
            "template_id": template["template_id"],
        }
        store = CreationFixture(db)
        with pytest.raises(SubjectError, match="path_request") as error:
            store.prepare("observer", **request, abilities=None)
        assert error.value.code == "TEMPLATE_CONFIG_UNSUPPORTED"
        assert _counts(db, core) == (0, 0, 0)
        templates.update(
            template_id=template["template_id"],
            expected_revision=1,
            config={
                "context_policy": {},
                "path_request": [{**config["path_request"][0], "deny": False}],
            },
        )
        request["template_revision"] = 2
        payload, existing = store.prepare("observer", **request, abilities=None)
        assert existing is None
        assert payload["model_options"] == {"temperature": 0.28}
        assert {"permission_request", "path_request"}.isdisjoint(payload)
        receipt, created = _management(core).create(SUBJECT_PRINCIPAL, **payload)
        assert created and store.finish(payload["request_id"], receipt["agent_id"]).changed
        assert _counts(db, core) == (1, 1, 1)
        saved = templates.get(template_id=template["template_id"], revision=1)
        assert saved["reference_count"] == 0
        assert saved["model"]["model_overrides"]["temperature"] == 0.28
        assert saved["context_policy"]["window"]["size"] == 256
        assert saved["path_request"][0]["deny"]
        actual = json.loads(
            core.agents._db.execute("SELECT config FROM agent_instances").fetchone()[0]
        )
        revised = templates.get(template_id=template["template_id"], revision=2)
        assert revised["reference_count"] == 1 and not revised["path_request"][0]["deny"]
        assert revised["permission_request"]["auto_approve"] == ["sample"]
        assert actual["model_overrides"]["temperature"] == 0.28
        assert actual["window"] is None and actual["context"] is None


def test_escaped_tags_exceed_page_budget_even_without_body(tmp_path: Path) -> None:
    """合法的转义标签可以使一条精简摘要也超过当前管理分页预算。"""
    tags = [str(i).zfill(2) + chr(1) * 126 for i in range(48)]
    metadata = dict(namespace="a" * 100, name="b" * 100, title=chr(1) * 160, tags=tags)
    with open_database(tmp_path / "subject.db") as db:
        store = TemplateFixture(db)
        first = store.create("observer", request_id="edge", config={"metadata": metadata}).value
        row = {
            k: first[k]
            for k in (
                "template_id",
                "revision",
                "is_latest",
                "format",
                "created_at",
                "updated_at",
                "archived_at",
                "reference_count",
            )
        }
        row["metadata"] = {
            k: first["metadata"][k] for k in ("namespace", "name", "title", "tags", "deprecated")
        }
        assert len(json.dumps(row, ensure_ascii=False).encode()) > PAGE_BYTES
        expected = {"items": [row], "next_cursor": None}
        assert store.list() == expected
        assert store.revisions(template_id=first["template_id"]) == expected
        assert len(json.dumps(expected, ensure_ascii=False).encode()) <= 40 * 1024


async def test_lost_core_receipt_never_probes_by_creating_after_archive(tmp_path, monkeypatch):
    """真实 Core 已提交但未收到回执时，归档期间同号重试不得探测性创建。"""
    path = tmp_path / "subject.db"
    _seed(path)
    calls = []
    ctx = SimpleNamespace(principal="observer", invocation_id=None, deadline=None)
    with open_core(tmp_path / "core.db") as core:

        async def lose(self, context, intent, before_send):
            before_send()
            receipt, created = _management(core).create(SUBJECT_PRINCIPAL, **encode(intent.payload))
            assert created
            calls.append(receipt)
            raise CreationError("CREATION_PENDING", "交付中断", "UNKNOWN")

        monkeypatch.setattr(KernelCoreAgents, "create", lose)
        with open_database(path) as db, _protocol(db, tmp_path) as protocol:
            with pytest.raises(ProviderFault) as lost:
                await protocol.invoke("/browser", ctx, "project_agent_create", dict(_AGENT))
            assert lost.value.effect == "UNKNOWN"
            Projects(db).archive(project_id=_PROJECT, expected_revision=0)
        with open_database(path) as db, _protocol(db, tmp_path) as protocol:
            with pytest.raises(ProviderFault) as pending:
                await protocol.invoke("/browser", ctx, "project_agent_create", dict(_AGENT))
            assert pending.value.code == "CREATION_PENDING" and pending.value.effect == "NO_EFFECT"
            assert len(calls) == 1 and _counts(db, core) == (1, 1, 0)
