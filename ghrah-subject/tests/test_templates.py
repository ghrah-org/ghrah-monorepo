import json
import sqlite3
from contextlib import closing
from pathlib import Path
from sqlite3 import connect

import pytest
from agentconf import AgentsConfig
from ghrah_subject.adapters.persistence import template_reader
from ghrah_subject.bootstrap.composition import compose_templates
from ghrah_subject.bootstrap.provider_host import invoke_template
from ghrah_subject.entity.common import CallContext
from ghrah_subject.storage import APPLICATION_ID, SCHEMA_VERSION, SubjectError, open_database
from ghrah_subject.validation import PAGE_BYTES, PAGE_SIZE
from template_fixture import TemplateFixture

MEMBER = {
    "namespace": "example",
    "name": "report",
    "member": "example.report.guide",
    "type": "skill",
    "version": "1.0.0",
    "ability_type": "external",
}


def _config(**overrides):
    config = {"metadata": {"namespace": "example", "name": "writer", "tags": ["doc", "doc"]}}
    config.update(overrides)
    return config


def test_current_database_persists_resources_and_template_revisions(tmp_path):
    path = tmp_path / "project.sqlite3"
    with open_database(path) as db:
        db.execute("INSERT INTO projects (project_id, name, description) VALUES ('p', '项目', '')")
        db.execute("INSERT INTO rooms VALUES ('r', 'p', '房间', 0, 0)")
        db.execute("INSERT INTO workspaces VALUES ('w', '/tmp/example')")
        db.execute("INSERT INTO project_workspaces VALUES ('p', 'w', '工作区', 1)")

    with open_database(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT COUNT(*) FROM room_members").fetchone()[0] == 0
        assert db.execute("SELECT name FROM projects").fetchone()[0] == "项目"
        assert db.execute("SELECT on_restart FROM projects").fetchone()[0] == "resume"
        assert db.execute("SELECT name FROM rooms").fetchone()[0] == "房间"
        assert db.execute("SELECT name FROM project_workspaces").fetchone()[0] == "工作区"
        store = TemplateFixture(db)
        config = _config(available_members=[MEMBER], path_request=[])
        first = store.create("observer", request_id="create", config=config)
        template_id = first.value["template_id"]
        assert first.value["metadata"] == {
            "namespace": "example",
            "name": "writer",
            "title": "",
            "description": "",
            "tags": ["doc"],
            "icon": "",
            "deprecated": False,
        }
        assert first.value["available_members"] == [MEMBER]
        assert first.value["model"] == {"endpoint_name": None, "model_overrides": None}
        assert first.value["prompt"] == {"system_prompt": ""}
        assert first.value["context_policy"] == {
            "max_iterations": -1,
            "communication_timeout": 300.0,
            "window": None,
            "overrides": None,
        }
        assert first.value["permission_request"] == {
            "auto_approve": [],
            "require_approval_by_default": True,
            "safe_extra_commands": [],
            "safe_extra_sub_commands": None,
        }
        assert first.value["format"] == "ghrah.agent-templates.v1"
        assert first.value["reference_count"] == 0
        assert "abilities" not in first.value
        assert not store.create("observer", request_id="create", config=config).changed
        with pytest.raises(SubjectError) as duplicate:
            store.create("observer", request_id="duplicate", config=config)
        assert duplicate.value.code == "CONFLICT"
        second = store.update(
            template_id=template_id, expected_revision=1, config={"title": "写作"}
        )
        assert second.value["revision"] == 2
        assert second.value["metadata"]["title"] == "写作"
        assert second.value["available_members"] == [MEMBER]
        with pytest.raises(SubjectError) as stale:
            store.update(template_id=template_id, expected_revision=1, config={"title": "过期"})
        assert stale.value.code == "REVISION_CONFLICT"
        listed = store.list(query="doc")["items"]
        assert [item["revision"] for item in listed] == [2]
        assert {key: listed[0]["metadata"][key] for key in ("namespace", "name")} == {
            "namespace": "example",
            "name": "writer",
        }
        assert store.archive(template_id=template_id, expected_revision=2).changed
        assert not store.archive(template_id=template_id, expected_revision=2).changed
        assert store.list()["items"] == []
        columns = [row[1] for row in db.execute("PRAGMA table_info(agent_templates)")]
        assert columns == [
            "template_id",
            "revision",
            "is_latest",
            "format",
            "metadata",
            "model",
            "prompt",
            "context_policy",
            "available_members",
            "permission_request",
            "path_request",
            "reference_count",
            "created_at",
            "updated_at",
            "archived_at",
        ]
        assert (
            db.execute(
                "SELECT count(*) FROM sqlite_master WHERE name = 'agent_template_revisions'"
            ).fetchone()[0]
            == 0
        )
        rows = db.execute("SELECT * FROM agent_templates ORDER BY revision").fetchall()
        assert [(row["revision"], row["is_latest"], row["reference_count"]) for row in rows] == [
            (1, 0, 0),
            (2, 1, 0),
        ]
        assert json.loads(rows[0]["metadata"])["name"] == "writer"
        assert json.loads(rows[0]["model"]) == {"endpoint_name": None, "model_overrides": None}
        assert json.loads(rows[0]["prompt"]) == {"system_prompt": ""}
        assert json.loads(rows[0]["available_members"]) == [MEMBER]
        assert json.loads(rows[0]["path_request"]) == []
        assert rows[0]["archived_at"] is not None

    with open_database(path) as db:
        store = TemplateFixture(db)
        assert [item["revision"] for item in store.revisions(template_id=template_id)["items"]] == [
            2,
            1,
        ]
        assert store.get(template_id=template_id, revision=1)["metadata"]["title"] == ""
        assert store.get(template_id=template_id, revision=1)["available_members"] == [MEMBER]
        members = store.members(template_id=template_id, revision=1)
        assert members == {
            "template_id": template_id,
            "revision": 1,
            "is_latest": False,
            "available_members": [MEMBER],
        }
        assert store.members(template_id=template_id)["revision"] == 2
        assert store.list(include_archived=True, query="写作")["items"][0]["revision"] == 2


def test_template_normalizes_members_tags_and_paths(tmp_path):
    paths = [
        {
            "scope": "package",
            "package": "demo.tools",
            "workspace_role": "main",
            "subpath": "docs",
            "access": "write",
            "deny": False,
        },
        {
            "scope": "agent",
            "workspace_role": "main",
            "subpath": "notes",
            "access": "read",
            "deny": True,
        },
    ]
    members = [
        {**MEMBER, "namespace": "zeta", "name": "tool", "member": "zeta.tool.zeta"},
        {
            **MEMBER,
            "version": None,
            "ability_type": "kernel",
            "namespace": "ghrah",
            "name": "core",
            "type": "operation",
            "member": "ghrah.core.end_task",
        },
    ]
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        value = store.create(
            "observer",
            request_id="normalized",
            config=_config(
                metadata={
                    "namespace": "demo",
                    "name": "normalized",
                    "tags": ["zeta", "alpha", "zeta"],
                },
                available_members=members,
                path_request=paths,
                permission_request={"safe_extra_sub_commands": [["git", ["status", "diff"]]]},
            ),
        ).value
        assert value["metadata"]["tags"] == ["alpha", "zeta"]
        assert [(item["member"], item["version"]) for item in value["available_members"]] == [
            ("ghrah.core.end_task", "0.1.0"),
            ("zeta.tool.zeta", "1.0.0"),
        ]
        assert [item["subpath"] for item in value["path_request"]] == ["notes", "docs"]
        assert value["permission_request"]["safe_extra_sub_commands"] == [
            ["git", ["status", "diff"]]
        ]
        bad_cases = [
            {"available_members": [{**MEMBER, "member": "example.other.guide"}]},
            {"available_members": [MEMBER, MEMBER]},
            {
                "available_members": [
                    {
                        **MEMBER,
                        "version": "  ",
                        "ability_type": "kernel",
                        "namespace": "ghrah",
                        "name": "core",
                        "type": "operation",
                        "member": "ghrah.core.end_task",
                    }
                ]
            },
            {"path_request": [paths[1], paths[1]]},
            {"extra": True},
            {"context_policy": {"communication_timeout": -2}},
        ]
        for index, change in enumerate(bad_cases):
            with pytest.raises(SubjectError) as invalid:
                store.create("observer", request_id=f"bad-{index}", config=_config(**change))
            assert invalid.value.code == "INVALID_ARGUMENT"


def test_template_rejects_two_versions_of_one_package_but_keeps_explicit_members(tmp_path):
    newer = {**MEMBER, "version": "2.0.0", "member": "example.report.other"}
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        with pytest.raises(SubjectError) as conflict:
            store.create(
                "observer",
                request_id="two-versions",
                config=_config(available_members=[MEMBER, newer]),
            )
        assert conflict.value.code == "TEMPLATE_VERSION_CONFLICT"
        saved = store.create(
            "observer",
            request_id="one-version",
            config=_config(
                available_members=[MEMBER, {**MEMBER, "member": "example.report.other"}]
            ),
        ).value
        assert [(item["member"], item["version"]) for item in saved["available_members"]] == [
            ("example.report.guide", "1.0.0"),
            ("example.report.other", "1.0.0"),
        ]


def test_template_records_explicit_kernel_versions_and_rejects_mixed_versions(tmp_path):
    kernel = {
        **MEMBER,
        "ability_type": "kernel",
        "namespace": "ghrah",
        "name": "core",
        "type": "operation",
        "version": "0.1.0",
        "member": "ghrah.core.end_task",
    }
    newer = {
        **kernel,
        "version": "0.3.0",
        "member": "ghrah.core.run_script",
    }
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        saved = store.create(
            "observer",
            request_id="kernel_version",
            config=_config(
                metadata={"namespace": "example", "name": "kernel_version"},
                available_members=[newer],
            ),
        ).value
        assert saved["available_members"] == [newer]
        assert store.get(template_id=saved["template_id"], revision=1)["available_members"] == [
            newer
        ]
        with pytest.raises(SubjectError) as conflict:
            store.create(
                "observer",
                request_id="kernel_conflict",
                config=_config(
                    metadata={"namespace": "example", "name": "kernel_conflict"},
                    available_members=[kernel, newer],
                ),
            )
        assert conflict.value.code == "TEMPLATE_VERSION_CONFLICT"


def test_summary_projection_never_reads_template_body(tmp_path: Path) -> None:
    """限制 SQLite 读取列，确保历史存在性、游标和查询均不依赖正文。"""
    path = tmp_path / "project.sqlite3"
    with open_database(path) as db:
        store = TemplateFixture(db)
        first = store.create(
            "observer",
            request_id="one",
            config=_config(
                metadata={
                    "namespace": "demo",
                    "name": "sample",
                    "title": "中文\x00标题",
                    "tags": ["示例"],
                }
            ),
        ).value
        other = store.create("observer", request_id="two", config=_config()).value
        db.execute("ALTER TABLE agent_templates ADD COLUMN private TEXT DEFAULT '不应泄漏'")
        db.execute("PRAGMA query_only=ON")
        allowed = {
            "template_id",
            "revision",
            "is_latest",
            "format",
            "metadata",
            "created_at",
            "updated_at",
            "archived_at",
            "reference_count",
        }

        def authorize(action, table, column, database, trigger):
            if (
                action == sqlite3.SQLITE_READ
                and table == "agent_templates"
                and column not in allowed
            ):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(authorize)
        ref = {"template_id": first["template_id"]}
        history = store.revisions(**ref)
        assert history == store.list(query="示例")
        (row,) = history["items"]
        assert row.keys() == allowed
        assert row["metadata"]["title"] == "中文\x00标题"
        assert (
            store.list(cursor={**ref, "revision": 1})["items"][0]["template_id"]
            == other["template_id"]
        )
        for bad in [0, True, 2, 2**53]:
            with pytest.raises(SubjectError) as failure:
                store.list(cursor={**ref, "revision": bad})
            assert failure.value.code == "INVALID_ARGUMENT"
        with pytest.raises(SubjectError, match="游标"):
            store.revisions(**ref, cursor={"template_id": other["template_id"], "revision": 1})
        with pytest.raises(SubjectError) as missing:
            store.revisions(template_id="0" * 32)
        assert missing.value.code == "NOT_FOUND"


def test_summary_pages_include_cursor_and_escaped_singletons(tmp_path: Path) -> None:
    """满页、超预算中间项、尾项与相邻普通项均恰好一次，标签不截断。"""
    tags = [chr(i) + chr(1) * 127 for i in range(1, 9)]
    tags += [chr(i) + chr(1) * 127 for i in range(14, 28)]
    tags += [str(i).zfill(2) + chr(1) * 126 for i in range(26)]
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        expected = []
        for i in range(25):
            large = i in (21, 24)
            metadata = {
                "namespace": "a" * 100,
                "name": "b" * 98 + str(i).zfill(2),
                "title": chr(1) * 160 if large else "中文",
                "tags": tags if large else [],
            }
            value = store.create("observer", request_id=str(i), config={"metadata": metadata}).value
            expected.append(value["template_id"])
        actual = []
        lengths = []
        cursor = None
        for _ in expected:
            page = store.list(cursor=cursor)
            items = page["items"]
            lengths.append(len(items))
            actual.extend(item["template_id"] for item in items)
            size = len(json.dumps(page, ensure_ascii=False).encode())
            if size > PAGE_BYTES:
                assert len(items) == 1 and size <= 40 * 1024
                assert items[0]["metadata"]["tags"] == sorted(tags)
            cursor = page["next_cursor"]
            if cursor is None:
                break
            assert cursor == {"template_id": actual[-1], "revision": 1}
        assert cursor is None and actual == expected
        assert lengths == [PAGE_SIZE, 1, 1, 2, 1]


def test_page_budget_includes_utf8_envelope_and_last_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正好容纳两条时保留两条，缩小一个字节就从第一条后续读。"""
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        first = store.create("observer", request_id="one", config=_config()).value
        ref = {"template_id": first["template_id"]}
        for revision in (1, 2):
            store.update(**ref, expected_revision=revision, config={"title": "中文" * 60})
        rows = store.revisions(**ref)["items"]
        two = {"items": rows[:2], "next_cursor": {**ref, "revision": 2}}
        exact = len(json.dumps(two, ensure_ascii=False).encode())
        monkeypatch.setattr(template_reader, "PAGE_BYTES", exact)
        assert store.revisions(**ref) == two
        monkeypatch.setattr(template_reader, "PAGE_BYTES", exact - 1)
        first_page = store.revisions(**ref)
        assert first_page == {"items": rows[:1], "next_cursor": {**ref, "revision": 3}}
        assert store.revisions(**ref, cursor=first_page["next_cursor"]) == {
            "items": rows[1:],
            "next_cursor": None,
        }


def test_templates_paginates_multiple_revisions_of_same_identity(tmp_path):
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        value = store.create("observer", request_id="first", config=_config()).value
        template_id = value["template_id"]
        for number in range(1, 24):
            store.update(
                template_id=template_id, expected_revision=number, config={"title": str(number)}
            )
        first = store.revisions(template_id=template_id)
        second = store.revisions(template_id=template_id, cursor=first["next_cursor"])
        assert [item["revision"] for item in first["items"] + second["items"]] == list(
            range(24, 0, -1)
        )
        assert second["next_cursor"] is None


async def test_template_protocol_queries_members_of_latest_or_specified_revision(tmp_path):
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        created = store.create(
            "observer", request_id="members", config=_config(available_members=[MEMBER])
        ).value
        template_id = created["template_id"]
        store.update(template_id=template_id, expected_revision=1, config={"available_members": []})
        conn = compose_templates(
            db, None, database=None, agentconf=None, formats=None, abilities=None
        )
        ctx = CallContext("observer", "agent-templates", None, None)
        assert (
            await invoke_template(
                conn, ctx, "template_members", {"template_id": template_id, "revision": 1}
            )
        ).value == {
            "template_id": template_id,
            "revision": 1,
            "is_latest": False,
            "available_members": [MEMBER],
        }
        assert (
            await invoke_template(conn, ctx, "template_members", {"template_id": template_id})
        ).value == {
            "template_id": template_id,
            "revision": 2,
            "is_latest": True,
            "available_members": [],
        }
        with pytest.raises(SubjectError) as missing:
            await conn.invoke(ctx, "template_members", {"template_id": template_id, "revision": 3})
        assert missing.value.code == "NOT_FOUND"
        with pytest.raises(SubjectError) as invalid:
            await conn.invoke(ctx, "template_members", {"template_id": template_id, "extra": True})
        assert invalid.value.code == "INVALID_ARGUMENT"


async def test_agentconf_port_only_returns_llm_endpoint_names(tmp_path):
    path = tmp_path / "agentconf.sqlite3"
    alias = " " + "用" * 254 + " "
    with AgentsConfig(path) as config:
        config.create_provider("fixture", "http", "http://127.0.0.1:1", api_key="fixture")
        config.create_model_endpoint("fixture", "default", "llm", "openai")
        config.create_model_endpoint("fixture", alias, "llm", "openai.chat_completions")
        config.create_model_endpoint("fixture", "x" * 257, "llm", "openai")
        config.create_model_endpoint(
            "fixture", "vector", "embedding", "openai", model_type="embedding"
        )
    with open_database(tmp_path / "project.sqlite3") as db:
        store = TemplateFixture(db)
        conn = compose_templates(
            db, None, database=path, agentconf=None, formats=None, abilities=None
        )
        ctx = CallContext("observer", "agent-templates", None, None)
        assert (await invoke_template(conn, ctx, "template_endpoints", {})).value == {
            "items": [alias, "default"],
            "next_cursor": None,
        }
        assert (
            await invoke_template(conn, ctx, "template_endpoints", {"cursor": alias})
        ).value == {
            "items": ["default"],
            "next_cursor": None,
        }
        filtered = compose_templates(
            db,
            None,
            database=path,
            agentconf=None,
            formats=["openai.chat_completions"],
            abilities=None,
        )
        assert (await invoke_template(filtered, ctx, "template_endpoints", {})).value == {
            "items": [alias],
            "next_cursor": None,
        }
        saved = store.create(
            "observer", request_id="alias", config=_config(model={"endpoint_name": alias})
        ).value
        assert store.get(template_id=saved["template_id"])["model"]["endpoint_name"] == alias


def test_previous_subject_schema_requires_fresh_directory(tmp_path):
    path = tmp_path / "previous.sqlite3"
    with closing(connect(path)) as db, db:
        db.execute("CREATE TABLE marker (value TEXT)")
        db.execute("INSERT INTO marker VALUES ('原数据')")
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION - 1}")
    with pytest.raises(ValueError, match="新的数据目录"), open_database(path):
        pytest.fail("旧库应被拒绝")
    with closing(connect(path)) as db:
        assert db.execute("SELECT value FROM marker").fetchone() == ("原数据",)
