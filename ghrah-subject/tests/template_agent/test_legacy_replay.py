"""用旧库的原始 JSON 回执验证指纹与快照的差异。"""

import json
from pathlib import Path

import pytest
import yaml
from ghrah_subject.storage import SubjectError, open_database
from jsonschema import Draft202012Validator
from template_fixture import TemplateFixture

SAMPLE = Path(__file__).parents[1] / "fixtures/template_creation_v15.json"


def test_old_receipt_survives_reopen_archive_and_current_reference_changes(tmp_path):
    sample = json.loads(SAMPLE.read_text())
    schema = Path(__file__).parents[2] / "protocol/subject/project/template_create.yaml"
    Draft202012Validator(yaml.safe_load(schema.read_text())["input"]).validate(
        {"request_id": "t", "config": sample["config"]}
    )
    path = tmp_path / "subject.db"
    receipt = sample["requests"]
    ref = sample["agent_templates"][0]["template_id"]
    with open_database(path) as db:
        db.execute(
            "INSERT INTO requests VALUES (:principal,:action,:request_id,:arguments,:result)",
            receipt,
        )
        db.executemany(
            """INSERT INTO agent_templates VALUES
            (:template_id,:revision,:is_latest,:format,:metadata,:model,:prompt,:context_policy,
            :available_members,:permission_request,:path_request,:reference_count,:created_at,:updated_at,:archived_at)""",
            sample["agent_templates"],
        )
        db.execute("INSERT INTO projects (project_id,name,description) VALUES ('p','项目','')")
        db.execute("INSERT INTO project_agents VALUES ('a','p',?,1,'agent','',0,1)", (ref,))
        TemplateFixture(db).archive(template_id=ref, expected_revision=2)
    with open_database(path) as db:
        before = db.total_changes
        store = TemplateFixture(db)
        current = store.get(template_id=ref, revision=1)
        assert current["archived_at"] and current["reference_count"] == 1
        replay = store.create(
            receipt["principal"], request_id=receipt["request_id"], config=sample["config"]
        )
        assert not replay.changed and replay.value == json.loads(receipt["result"])
        assert replay.value["reference_count"] == 0 and replay.value["archived_at"] is None
        assert db.total_changes == before
        assert dict(db.execute("SELECT * FROM requests").fetchone()) == receipt


def test_original_request_order_and_missing_groups_do_not_collapse_into_snapshot(tmp_path):
    path = tmp_path / "subject.db"
    member = {"namespace": "test", "name": "tools", "version": "1"}
    items = [{**member, "member": "test.tools." + name} for name in ("z", "a")]
    meta = {"namespace": "demo", "name": "writer", "tags": ["z", " a ", "z"]}
    config = {"metadata": meta, "available_members": items}
    with open_database(path) as db:
        store = TemplateFixture(db)
        first = store.create("owner", request_id="c", config=config).value
        assert first["available_members"][0]["member"] == "test.tools.a"
        args = json.loads(db.execute("SELECT arguments FROM requests").fetchone()[0])
        assert args["available_members"][0]["member"] == "test.tools.z"
        assert args["model"] is None and args["prompt"] is None and args["path_request"] == []
        assert args["metadata"]["tags"] == ["a", "z"]
        assert store.create(
            "second", request_id="c", config={"metadata": {**meta, "name": "other"}}
        ).changed
    with open_database(path) as db:
        store = TemplateFixture(db)
        same = {**config, "prompt": None, "metadata": {**meta, "tags": ["a", "z"]}}
        assert store.create("owner", request_id="c", config=same).value == first
        for changed in [{"prompt": {}}, {"model": {}}, {"available_members": items[::-1]}]:
            with pytest.raises(SubjectError) as exc:
                store.create("owner", request_id="c", config={**config, **changed})
            assert exc.value.code == "IDEMPOTENCY_CONFLICT"
        assert db.total_changes == 0
