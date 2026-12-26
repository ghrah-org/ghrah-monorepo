# SPDX-License-Identifier: Apache-2.0
"""重放管理器交付的旧输入，并检查工作目录、保护边界和旧数据。"""

import json
import logging
import sqlite3
import tomllib
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.bootstrap.observer import publish_ui
from ghrah_subject.config import DB_PATH, ENV_KEYS, INTENT_FILE, SubjectConfig, resolve_launch
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.workspace_store import FILE, open_workspace

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests/fixtures/launch-cases-v1.json").read_bytes())


def _inputs(base, keys=()):
    return {
        "schema": 1,
        "base_dir": str(base),
        "manifest": str(base / "runtime-plan.json"),
        "environment": list(keys),
        "init_protected": [],
    }


def test_launch_declaration_matches_application():
    definition = tomllib.loads((ROOT / "services/subject.toml").read_text())
    defaults = tomllib.loads((ROOT / "launch-defaults-v1.toml").read_text())
    assert definition["config"]["defaults_artifact"] == "launch-defaults"
    assert defaults == {"launch_inputs": {"schema": 1, "environment": list(ENV_KEYS)}}
    assert CASES["schema"] == 1


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["name"])
def test_launch_parity(case, tmp_path, monkeypatch):
    base = tmp_path / "base"
    base.mkdir()
    settings, env = case["settings"], case["environment"]
    monkeypatch.chdir(base)
    if "error" in case:
        with pytest.raises(ValueError, match=case["error"]):
            SubjectConfig.from_env(settings, env)
    else:
        previous = SubjectConfig.from_env(settings, env)
    monkeypatch.chdir(tmp_path)
    launch = {**settings, "launch_inputs": _inputs(base, env)}
    if "error" in case:
        with pytest.raises(ValueError, match=case["error"]):
            resolve_launch(launch, env)
    else:
        result, _, selected = resolve_launch(launch, env)
        assert selected.keys() == env.keys()
        assert result == previous
        for key, value in case["expected"].items():
            if key == "log_level":
                assert logging.getLevelName(result.log_level) == value
            else:
                assert getattr(result, key) == base / value
    assert not list(base.iterdir())


@pytest.mark.parametrize(
    "changes",
    [
        {"environment": [DB_PATH, DB_PATH]},
        {"environment": ["HOME"]},
        {"environment": ["GHRAH_SUBJECT_LOG_LEVEL"]},
        {"base_dir": "relative"},
        {"manifest": "relative"},
        {"init_protected": ["relative"]},
        {"schema": True},
        {"unknown": {}},
        {"intent_dir": "/unprotected"},
    ],
)
def test_reject_invalid_launch_before_open(tmp_path, changes):
    with pytest.raises(ValueError):
        resolve_launch(
            {"data_dir": "data", "launch_inputs": _inputs(tmp_path) | changes},
            {DB_PATH: "data/project.sqlite3", "HOME": "/ignored"},
        )
    assert not list(tmp_path.iterdir())


def test_no_ambient_config_or_dual_owner(tmp_path):
    raw = _inputs(tmp_path)
    settings = {"launch_inputs": raw, "data_dir": "data"}
    result, config, selected = resolve_launch(settings, {DB_PATH: "other.sqlite"})
    assert result.database == tmp_path / "data/project.sqlite3"
    assert config["instance_storage"]["manifest"] == raw["manifest"]
    assert not selected and "instance_storage" not in settings
    with pytest.raises(ValueError, match="混用"):
        resolve_launch(settings | {"instance_storage": {}}, {})
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / INTENT_FILE).touch()
    raw.update(intent_dir=str(tmp_path / "init"), init_protected=[str(tmp_path / "init")])
    with pytest.raises(ValueError, match="显式迁移"):
        resolve_launch(settings, {})


def test_unknown_databases_and_invalid_roots(tmp_path):
    settings = {"launch_inputs": _inputs(tmp_path), "data_dir": "data", "project_data_root": "root"}
    root = tmp_path / "root"
    root.touch()
    with pytest.raises(ValueError, match="目录"):
        resolve_launch(settings, {})
    (tmp_path / "link").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="符号链接"):
        resolve_launch(settings | {"project_data_root": "link"}, {})

    def foreign(path):
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE foreign_data (id TEXT)")
        return path.read_bytes()

    unknown = tmp_path / "unknown.db"
    before = foreign(unknown)
    with pytest.raises(ValueError, match="不兼容"), open_database(unknown):
        pytest.fail("未知数据库不能成为项目库")
    assert unknown.read_bytes() == before
    with open_database(tmp_path / "project.db") as db:
        key = Projects(db).create("caller", request_id="create", name="sample").value["project_id"]
        (tmp_path / key).mkdir()
        target = tmp_path / key / FILE
        before = foreign(target)
        with pytest.raises(SubjectError, match="未知"), open_workspace(db, key, base=tmp_path):
            pytest.fail("未知数据库不能成为工作区库")
        assert target.read_bytes() == before


def test_second_writer_refused(tmp_path):
    path = tmp_path / "project.sqlite3"
    with open_database(path):
        with pytest.raises(ValueError, match="已有运行实例"), open_database(path):
            pytest.fail("禁止第二个写者")


async def test_publisher_rejects_partial_receipt():
    caller = AsyncMock()
    caller.open_receipt.return_value = {"domain_id": "web", "handle_id": "h"}
    caller.call.return_value = {"changed": True}
    config = {"observer_publication": {"path": "/observer", "descriptor": {}}}
    with pytest.raises(ProviderFault) as fault:
        await publish_ui(caller, config, {"observer_domain": "web", "generation": 1})
    assert fault.value.code == "PROTOCOL_ERROR"
    caller.close.assert_awaited_once_with("h")
