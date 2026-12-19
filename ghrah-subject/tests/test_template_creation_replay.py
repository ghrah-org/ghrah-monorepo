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
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.management import AgentManagement
from ghrah.core import Core, open_core
from ghrah_core.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah_subject.agent_deletion import AgentDeletions
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.project_agents import ProjectAgents
from ghrah_subject.projects import Projects
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.template_store import Templates
from ghrah_subject.validation import PAGE_BYTES
from ghrah_subject.workspaces import Workspaces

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
        db, data_dir=directory, agent_management=(None, "core", {"path": "", "token": ""})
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
        templates = Templates(db)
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
        store = AgentStore(db)
        if stage != "prepared":
            receipt, changed = _management(core).create(SUBJECT_PRINCIPAL, **payload)
            assert changed
            original = receipt["agent_id"]
        if stage in {"registered", "deleted"}:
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
        store = AgentStore(db)
        with pytest.raises(SubjectError) as conflict:
            store.prepare("observer", **_AGENT, abilities=[])
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        dispatches = []

        async def remote(self, action: str, arguments: dict) -> dict:
            assert action == "agent_create" and arguments == payload
            receipt, created = _management(core).create(SUBJECT_PRINCIPAL, **arguments)
            dispatches.append(created)
            return receipt

        monkeypatch.setattr(ProjectAgents, "_core", remote)
        context = SimpleNamespace(principal="observer")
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


async def test_archived_template_replays_unsent_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """记录模板归档后新号被拒绝、旧号仍能首次派发的现状。"""
    path = tmp_path / "subject.db"
    sample = _seed(path)
    with open_database(path) as db:
        Templates(db).archive(template_id=_TEMPLATE, expected_revision=2)
    with (
        open_database(path) as db,
        open_core(tmp_path / "core.db") as core,
        _protocol(db, tmp_path) as protocol,
    ):
        context = SimpleNamespace(principal="observer")
        calls = []

        async def remote(self, action: str, payload: dict) -> dict:
            assert action == "agent_create"
            calls.append(payload)
            receipt, created = _management(core).create(SUBJECT_PRINCIPAL, **payload)
            assert created
            return receipt

        monkeypatch.setattr(ProjectAgents, "_core", remote)
        with pytest.raises(SubjectError) as rejected:
            await protocol.invoke(
                "/browser", context, "project_agent_create", {**_AGENT, "request_id": "new"}
            )
        assert rejected.value.code == "TEMPLATE_ARCHIVED"
        assert not calls and _counts(db, core) == (1, 0, 0)
        result = await protocol.invoke("/browser", context, "project_agent_create", dict(_AGENT))
        assert result.changed and calls == [json.loads(sample["agent_creations"]["payload"])]
        assert _counts(db, core) == (1, 1, 1)


async def test_project_archived_after_core_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用事件精确暂停真实 Core 提交后的回执，记录归档阻止登记与恢复后重放。"""
    with (
        open_database(tmp_path / "subject.db") as db,
        open_core(tmp_path / "core.db") as core,
        _protocol(db, tmp_path) as protocol,
    ):
        context = SimpleNamespace(principal="observer")
        project = Projects(db).create("observer", request_id="p", name="项目").value
        config = json.loads(_SAMPLE.read_text(encoding="utf-8"))["config"]
        template = Templates(db).create("observer", request_id="t", config=config).value
        scope = {"project_id": project["project_id"]}
        request = {**_AGENT, **scope, "template_id": template["template_id"]}
        api = _management(core)
        committed, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def remote(self, action: str, payload: dict) -> dict:
            assert action == "agent_create" and not db.in_transaction
            receipt, created = api.create(SUBJECT_PRINCIPAL, **payload)
            calls.append((payload["request_id"], receipt["agent_id"], created))
            committed.set()
            await release.wait()
            return receipt

        monkeypatch.setattr(ProjectAgents, "_core", remote)

        async def create():
            return await protocol.invoke("/browser", context, "project_agent_create", request)

        async def interrupted_creation() -> None:
            with pytest.raises(SubjectError) as failed:
                await create()
            assert failed.value.code == "PROJECT_ARCHIVED"

        async with asyncio.timeout(5):
            async with asyncio.TaskGroup() as group:
                group.create_task(interrupted_creation())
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
            with pytest.raises(SubjectError) as retry:
                await create()
            assert retry.value.code == "PROJECT_ARCHIVED"
            assert len(calls) == 1 and _counts(db, core) == (1, 1, 0)
            await protocol.invoke(
                "/browser", context, "project_restore", {**scope, "expected_revision": 1}
            )
            result = await create()
            assert result.changed and _counts(db, core) == (1, 1, 1)
            assert result.value["agent_id"] == agent_id
            assert calls == [
                (frozen["core_request_id"], agent_id, created) for created in (True, False)
            ]
            assert not (await create()).changed and len(calls) == 2


def test_registered_agent_reference_and_effective_config(tmp_path: Path) -> None:
    """独立核对正常创建后的修订引用数、模板申请和实例实际配置。"""
    with (
        open_database(tmp_path / "subject.db") as db,
        open_core(tmp_path / "core.db") as core,
    ):
        project = Projects(db).create("observer", request_id="p", name="项目").value
        config = json.loads(_SAMPLE.read_text(encoding="utf-8"))["config"]
        templates = Templates(db)
        template = templates.create("observer", request_id="t", config=config).value
        request = {
            **_AGENT,
            "project_id": project["project_id"],
            "template_id": template["template_id"],
        }
        store = AgentStore(db)
        payload, existing = store.prepare("observer", **request, abilities=None)
        assert existing is None
        assert {"model_options", "permission_request", "path_request"}.isdisjoint(payload)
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
        assert actual["model_overrides"]["temperature"] is None
        assert actual["window"] is None and actual["context"] is None


def test_escaped_tags_exceed_page_budget_even_without_body(tmp_path: Path) -> None:
    """合法的转义标签可以使一条精简摘要也超过当前管理分页预算。"""
    tags = [str(i).zfill(2) + chr(1) * 126 for i in range(48)]
    metadata = dict(namespace="a" * 100, name="b" * 100, title=chr(1) * 160, tags=tags)
    with open_database(tmp_path / "subject.db") as db:
        store = Templates(db)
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
