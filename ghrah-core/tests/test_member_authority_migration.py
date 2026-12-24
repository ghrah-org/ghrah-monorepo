import json
import sqlite3

import pytest
from ghrah.legacy.persistence.database import APPLICATION_ID
from ghrah.legacy.persistence.schema import (
    SCHEMA_VERSION,
    initialize_database,
)


def _legacy_database(path):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE agent_instances (
            agent_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            config TEXT NOT NULL,
            members TEXT NOT NULL,
            surface TEXT,
            mcp_refs TEXT NOT NULL DEFAULT '[]',
            incarnation_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE ability_grants (
            agent_id TEXT NOT NULL,
            package TEXT NOT NULL,
            version TEXT NOT NULL,
            member TEXT NOT NULL,
            source TEXT NOT NULL,
            allowed INTEGER NOT NULL
        );
        CREATE TABLE tool_bindings (
            binding_id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            name TEXT NOT NULL,
            package TEXT NOT NULL,
            version TEXT NOT NULL,
            member TEXT NOT NULL,
            agent_default INTEGER NOT NULL
        );
        """
    )
    members = [
        {
            "member": "ghrah.core.describe_tool",
            "type": "operation",
            "axes": {"visible": True, "bind": False},
        },
        {
            "member": "ghrah.core.load_skill",
            "type": "operation",
            "version": None,
            "axes": {"visible": True, "bind": True, "tools": {"load_skill": {"id": "new"}}},
        },
        {
            "member": "ghrah.fs.read_file",
            "type": "operation",
            "version": "0.2.0",
            "axes": {"visible": True, "bind": False},
        },
        {
            "member": "ghrah.core.end_task",
            "type": "operation",
            "version": "0.1.0",
            "axes": {"visible": True, "bind": True, "tools": {"end_task": {"id": "old"}}},
        },
    ]
    db.execute(
        "INSERT INTO agent_instances VALUES (?, ?, ?, ?, NULL, '[]', NULL, 't', 't')",
        ("agent-a", "迁移助手", "{}", json.dumps(members)),
    )
    db.executemany(
        "INSERT INTO ability_grants VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("agent-a", "ghrah.core", "0.2.0", "describe_tool", "template", 1),
            ("agent-a", "ghrah.core", "0.1.0", "load_skill", "template", 1),
            ("agent-a", "ghrah.fs", "0.2.0", "read_file", "template", 1),
            ("agent-a", "ghrah.core", "0.1.0", "end_task", "admin", 0),
        ],
    )
    db.execute(
        "INSERT INTO tool_bindings VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("binding-read", "agent-a", "read_file", "ghrah.fs", "0.2.0", "read_file", 1),
    )
    db.execute(
        "INSERT INTO tool_bindings VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("binding-describe", "agent-a", "inspect", "ghrah.core", "0.2.0", "describe_tool", 0),
    )
    db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    db.execute("PRAGMA user_version = 39")
    db.commit()
    return db


def test_legacy_grant_and_binding_facts_migrate_only_into_members(tmp_path):
    db = _legacy_database(tmp_path / "core.db")
    initialize_database(db)
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 40
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    assert "ability_grants" not in tables
    assert "tool_bindings" not in tables
    members = {
        row["member"]: row
        for row in json.loads(
            db.execute("SELECT members FROM agent_instances WHERE agent_id = 'agent-a'").fetchone()[
                0
            ]
        )
    }
    describe = members["ghrah.core.describe_tool"]
    assert describe["version"] == "0.2.0"
    assert describe["axes"]["bind"] is True
    assert describe["axes"]["tools"]["inspect"] == {"id": "binding-describe", "default": False}

    load = members["ghrah.core.load_skill"]
    assert load["version"] == "0.1.0"
    assert load["axes"]["bind"] is True
    assert load["axes"]["tools"]["load_skill"] == {"id": "new"}

    read = members["ghrah.fs.read_file"]
    assert read["version"] == "0.2.0"
    assert read["axes"]["bind"] is True
    assert read["axes"]["tools"]["read_file"] == {"id": "binding-read", "default": True}

    end = members["ghrah.core.end_task"]
    assert end["axes"]["bind"] is False
    assert end["axes"]["admin_denied"] is True
    assert "tools" not in end["axes"]

    before = db.execute("SELECT members FROM agent_instances").fetchone()[0]
    initialize_database(db)
    assert db.execute("SELECT members FROM agent_instances").fetchone()[0] == before
    db.close()


def test_abandoned_authority_schema_rolls_back_to_current_schema(tmp_path):
    db = sqlite3.connect(tmp_path / "core.db")
    initialize_database(db)
    before = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    db.execute(
        """
        CREATE TABLE turn_applied_abilities (
            turn_id TEXT PRIMARY KEY,
            members TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )
        """
    )
    db.execute("PRAGMA user_version = 41")
    db.commit()

    initialize_database(db)

    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 40
    after = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    assert after == before - {"turn_applied_abilities"}
    initialize_database(db)
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    db.close()


def test_unknown_core_schema_version_is_still_rejected(tmp_path):
    db = sqlite3.connect(tmp_path / "core.db")
    initialize_database(db)
    db.execute("PRAGMA user_version = 42")
    db.commit()

    with pytest.raises(ValueError, match="Core 数据库版本不兼容"):
        initialize_database(db)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 42
    db.close()
