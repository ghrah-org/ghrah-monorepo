# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0


"""运行意图库只认领已核实的结构和身份。"""

import sqlite3
from contextlib import closing

import pytest
from ghrah_service_manager.agent_intents import (
    APPLICATION_ID,
    FILE,
    open_agent_intents,
    preflight_agent_intents,
)
from ghrah_service_manager.migrate_agent_intents import migrate_copy

LEGACY = "CREATE TABLE IF NOT EXISTS running (agent_id TEXT PRIMARY KEY, project_id TEXT NOT NULL);"
FIRST = {"project_id": "1" * 32, "agent_id": "a" * 32}
SECOND = {"project_id": "2" * 32, "agent_id": "b" * 32}


def _legacy(path):
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.execute(LEGACY)
        db.executemany("INSERT INTO running VALUES (:agent_id, :project_id)", [SECOND, FIRST])


def test_initialize_reopen_and_scope(tmp_path):
    with open_agent_intents(tmp_path) as intents:
        assert intents.set_running(FIRST, True)
        assert not intents.set_running(FIRST, True)
        assert intents.set_running(SECOND, True)
        with pytest.raises(ValueError, match="其他 Project"):
            intents.set_running({**SECOND, "agent_id": FIRST["agent_id"]}, False)
        with pytest.raises(ValueError, match="身份"):
            intents.set_running({**SECOND, "agent_id": "bad"}, True)
    path = tmp_path / FILE
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA application_id").fetchone() == (APPLICATION_ID,)
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
    before = path.read_bytes()
    preflight_agent_intents(tmp_path)
    assert path.read_bytes() == before
    with open_agent_intents(tmp_path) as intents:
        assert intents.running() == [FIRST, SECOND]
        assert intents.set_running(FIRST, False)
        assert not intents.set_running(FIRST, False)
        assert intents.running() == [SECOND]


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE legacy(x); INSERT INTO legacy VALUES (1); PRAGMA user_version=999;",
        "PRAGMA application_id=123;",
        LEGACY + "PRAGMA user_version=1;",
        LEGACY + f"PRAGMA application_id={APPLICATION_ID}; PRAGMA user_version=1;",
        LEGACY + "CREATE INDEX other ON running(project_id);",
        LEGACY + "CREATE TRIGGER bad AFTER DELETE ON running BEGIN SELECT 1; END;",
        LEGACY + "INSERT INTO running VALUES (NULL, '11111111111111111111111111111111');",
        LEGACY + "INSERT INTO running VALUES ('bad', 'broken');",
        "CREATE TABLE running (agent_id TEXT, project_id TEXT NOT NULL);",
        None,
    ],
)
def test_reject_unrecognized_without_writes(tmp_path, sql):
    path = tmp_path / FILE
    if sql is None:
        path.write_bytes(b"broken SQLite file")
    else:
        with closing(sqlite3.connect(path)) as db:
            db.executescript(sql)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="运行意图库"):
        preflight_agent_intents(tmp_path)
    with pytest.raises(ValueError, match="运行意图库"), open_agent_intents(tmp_path):
        pytest.fail("未知库不能用于启动")
    with pytest.raises((ValueError, sqlite3.Error)):
        migrate_copy(tmp_path)
    assert path.read_bytes() == before
    assert not (tmp_path / (FILE + ".bak")).exists()
    if sql and "999" in sql:
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (999,)
            assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("legacy",)]
            assert db.execute("SELECT * FROM legacy").fetchall() == [(1,)]


def test_legacy_requires_offline_migration_and_retains_backup(tmp_path):
    path = tmp_path / FILE
    _legacy(path)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="显式迁移"):
        preflight_agent_intents(tmp_path)
    with pytest.raises(ValueError, match="显式迁移"), open_agent_intents(tmp_path):
        pytest.fail("不允许自动升级")
    assert path.read_bytes() == before
    assert migrate_copy(tmp_path) == 2
    with open_agent_intents(tmp_path) as intents:
        assert intents.running() == [FIRST, SECOND]
    backup = tmp_path / (FILE + ".bak")
    assert backup.read_bytes() == before
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM running").fetchone() == (2,)


def test_interrupted_migration_keeps_original_and_never_overwrites_backup(tmp_path, monkeypatch):
    path = tmp_path / FILE
    _legacy(path)
    before = path.read_bytes()

    def interrupt(*args):
        raise OSError("interrupted")

    monkeypatch.setattr("ghrah_service_manager.migrate_agent_intents.os.replace", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        migrate_copy(tmp_path)
    with pytest.raises(FileExistsError):
        migrate_copy(tmp_path)
    assert path.read_bytes() == (tmp_path / (FILE + ".bak")).read_bytes() == before


def test_foreign_wal_database_does_not_gain_sidecars(tmp_path):
    path = tmp_path / FILE
    with closing(sqlite3.connect(path)) as db:
        db.executescript("PRAGMA journal_mode=WAL; PRAGMA user_version=999;")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="WAL"):
        preflight_agent_intents(tmp_path)
    assert list(tmp_path.iterdir()) == [path]
    with pytest.raises(ValueError, match="WAL"), open_agent_intents(tmp_path):
        pytest.fail("未知 WAL 库不能用于启动")
    assert not list(tmp_path.glob(FILE + "-*"))
    assert path.read_bytes() == before
