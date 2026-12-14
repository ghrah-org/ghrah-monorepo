from contextlib import closing
from sqlite3 import connect

import pytest
from agentconf import AgentsConfig
from ghrah_subject.storage import (
    APPLICATION_ID,
    SCHEMA_VERSION,
    SubjectError,
    open_database,
)
from ghrah_subject.template_protocol import TemplateProtocol
from ghrah_subject.template_store import Templates


def test_current_database_persists_resources_and_template_revisions(tmp_path):
    path = tmp_path / "project.sqlite3"
    with open_database(path) as db:
        db.execute("INSERT INTO projects (project_id, name, description) VALUES ('p', '项目', '')")
        db.execute("INSERT INTO rooms VALUES ('r', 'p', '房间', 0, 0)")
        db.execute("INSERT INTO workspaces VALUES ('w', '/tmp/example')")
        db.execute("INSERT INTO project_workspaces VALUES ('p', 'w', '工作区', 1)")

    ref = {"package": "example.report", "version": "1.0.0", "member": "guide", "kind": "skill"}
    with open_database(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT COUNT(*) FROM room_members").fetchone()[0] == 0
        assert db.execute("SELECT name FROM projects").fetchone()[0] == "项目"
        assert db.execute("SELECT on_restart FROM projects").fetchone()[0] == "resume"
        assert db.execute("SELECT name FROM rooms").fetchone()[0] == "房间"
        assert db.execute("SELECT name FROM project_workspaces").fetchone()[0] == "工作区"
        store = Templates(db)
        config = {
            "namespace": "example",
            "name": "writer",
            "tags": ["doc", "doc"],
            "abilities": [ref],
        }
        first = store.create("observer", request_id="create", config=config)
        template_id = first.value["template_id"]
        assert first.value["tags"] == ["doc"]
        assert not store.create("observer", request_id="create", config=config).changed
        with pytest.raises(SubjectError) as duplicate:
            store.create("observer", request_id="duplicate", config=config)
        assert duplicate.value.code == "CONFLICT"
        second = store.update(
            template_id=template_id, expected_revision=1, config={"title": "写作"}
        )
        assert second.value["revision"] == 2
        assert second.value["abilities"] == [ref]
        with pytest.raises(SubjectError) as stale:
            store.update(template_id=template_id, expected_revision=1, config={"title": "过期"})
        assert stale.value.code == "REVISION_CONFLICT"
        assert [item["revision"] for item in store.list(query="doc")["items"]] == [2]
        assert store.archive(template_id=template_id, expected_revision=2).changed
        assert not store.archive(template_id=template_id, expected_revision=2).changed
        assert store.list()["items"] == []

    with open_database(path) as db:
        store = Templates(db)
        assert [item["revision"] for item in store.revisions(template_id=template_id)["items"]] == [
            2,
            1,
        ]
        assert store.get(template_id=template_id, revision=1)["title"] == ""
        assert store.get(template_id=template_id, revision=1)["abilities"] == [ref]
        assert store.list(include_archived=True, query="写作")["items"][0]["revision"] == 2


def test_templates_paginates_multiple_revisions_of_same_identity(tmp_path):
    with open_database(tmp_path / "project.sqlite3") as db:
        store = Templates(db)
        value = store.create(
            "observer", request_id="first", config={"namespace": "example", "name": "writer"}
        ).value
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


def test_agentconf_port_only_returns_llm_endpoint_names(tmp_path):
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
        store = Templates(db)
        conn = TemplateProtocol(store, path)
        assert conn.invoke("observer", "template_endpoints", {}) == {
            "items": [alias, "default"],
            "next_cursor": None,
        }
        assert conn.endpoints(cursor=alias) == {"items": ["default"], "next_cursor": None}
        filtered = TemplateProtocol(store, path, ["openai.chat_completions"])
        assert filtered.endpoints() == {"items": [alias], "next_cursor": None}
        saved = store.create(
            "observer",
            request_id="alias",
            config={"namespace": "example", "name": "alias", "endpoint_name": alias},
        ).value
        assert store.get(template_id=saved["template_id"])["endpoint_name"] == alias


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
