import sqlite3
from contextlib import closing

import pytest
from ghrah.legacy.core import open_core
from ghrah.legacy.persistence.database import APPLICATION_ID
from ghrah.legacy.persistence.schema import SCHEMA_VERSION


@pytest.mark.parametrize("version", [1, 27, 35, 39, 40, SCHEMA_VERSION - 2, SCHEMA_VERSION - 1])
def test_previous_core_schema_requires_fresh_directory(tmp_path, version):
    database = tmp_path / "previous.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE marker (value TEXT NOT NULL)")
        db.execute("INSERT INTO marker VALUES ('原数据')")
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {version}")
    with pytest.raises(ValueError, match="新的数据目录"), open_core(database):
        pytest.fail("旧库应被拒绝")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT value FROM marker").fetchone() == ("原数据",)
        assert db.execute("PRAGMA user_version").fetchone() == (version,)
