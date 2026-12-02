# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""旧关系库在保留既有授权的前提下升级到策略 schema。

只验证「标识改名、不丢授权」：老库打开后列名切换为 ``scope``，已有行保留，
版本标记升到 8，已有授予无写根。
"""

from __future__ import annotations

from pathlib import Path

import aiosqlite
import pytest
from ghrah.protocol.permission_control import PermissionPolicy

from ghrah.ability.access.store import (
    AbilityAccessStore,
    AccessError,
    AccessIdentity,
    PermissionPolicyConflictError,
)

_V5_SCHEMA = """
CREATE TABLE ability_tree_schema (version INTEGER PRIMARY KEY CHECK(version=5));
INSERT INTO ability_tree_schema VALUES(5);
CREATE TABLE ability_versions (
 project TEXT NOT NULL, digest TEXT NOT NULL, definition TEXT NOT NULL,
 implementation TEXT NOT NULL, manifest TEXT NOT NULL DEFAULT '{}',
 PRIMARY KEY(project,digest));
CREATE TABLE ability_content (
 project TEXT NOT NULL, digest TEXT NOT NULL, data BLOB NOT NULL,
 PRIMARY KEY(project,digest));
CREATE TABLE ability_instances (
 project TEXT NOT NULL, id TEXT NOT NULL, digest TEXT NOT NULL, root TEXT NOT NULL,
 revision INTEGER NOT NULL, PRIMARY KEY(project,id));
CREATE TABLE ability_agents (
 project TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
 PRIMARY KEY(project,id));
CREATE TABLE ability_grants (
 project TEXT NOT NULL, agent TEXT NOT NULL, alias TEXT NOT NULL, instance TEXT NOT NULL,
 members TEXT NOT NULL, roots TEXT NOT NULL, revision INTEGER NOT NULL,
 content TEXT NOT NULL DEFAULT '[]', axes TEXT NOT NULL DEFAULT '{}',
 source TEXT NOT NULL DEFAULT 'admin',
 PRIMARY KEY(project,agent,alias));
CREATE TABLE ability_tools (
 project TEXT NOT NULL, agent TEXT NOT NULL, name TEXT NOT NULL, alias TEXT NOT NULL,
 member TEXT NOT NULL, grant_revision INTEGER NOT NULL, revision INTEGER NOT NULL,
 PRIMARY KEY(project,agent,name));
CREATE TABLE ability_changes (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, agent TEXT NOT NULL,
 revision INTEGER NOT NULL, reason TEXT NOT NULL, actor TEXT,
 before_revision INTEGER, version_digest TEXT,
 source TEXT NOT NULL DEFAULT 'admin', policy TEXT);
CREATE TABLE ability_registrations (
 project TEXT NOT NULL, agent TEXT NOT NULL, token TEXT NOT NULL, state TEXT NOT NULL,
 owned_revision INTEGER NOT NULL, PRIMARY KEY(project,agent));
CREATE INDEX idx_ability_changes_project_seq ON ability_changes(project,seq);
"""


@pytest.mark.parametrize(("version", "tenant"), [(5, "project"), (6, "scope"), (7, "scope")])
async def test_upgrade_keeps_grants(tmp_path: Path, version: int, tenant: str) -> None:
    """v5 至 v7 的授权行在升级后均可读取。"""
    db_path = tmp_path / "action_chain.db"
    async with aiosqlite.connect(db_path) as db:
        schema = _V5_SCHEMA
        if version != 5:
            schema = schema.replace("version=5", f"version={version}")
            schema = schema.replace("VALUES(5)", f"VALUES({version})")
            schema = schema.replace("project", "scope")
        await db.executescript(schema)
        await db.execute(
            "INSERT INTO ability_grants VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                "scope-a",
                "alice",
                "files",
                "files-alice",
                '["read_file"]',
                '["/tmp"]',
                1,
                "[]",
                "{}",
                "admin",
            ),
        )
        await db.execute("INSERT INTO ability_agents VALUES(?,?,?)", ("scope-a", "alice", 7))
        await db.commit()

    if version == 7:
        offline = await AbilityAccessStore.open(
            db_path,
            "scope-a",
            operators=frozenset({"deployment"}),
            runs=lambda agent: None,
            read_only=True,
        )
        try:
            rows = await offline.grants(
                AccessIdentity("scope-a", "deployment", None, operator=True), "alice"
            )
            assert rows[0].shell_write_roots == ()
        finally:
            await offline.close()

    store = await AbilityAccessStore.open(
        db_path,
        "scope-a",
        operators=frozenset({"deployment"}),
        runs=lambda agent: "alice-run",
    )
    try:
        assert store.scope_id == "scope-a"
        grants = await store.grants(
            AccessIdentity("scope-a", "deployment", None, operator=True), "alice"
        )
        assert [grant.alias for grant in grants] == ["files"]
        assert grants[0].roots == ("/tmp",) and grants[0].shell_write_roots == ()
        async with store._db.execute("PRAGMA table_info(ability_grants)") as cursor:
            columns = {row["name"] for row in await cursor.fetchall()}
        assert "scope" in columns and "project" not in columns
        async with store._db.execute("SELECT version FROM ability_tree_schema") as cursor:
            row = await cursor.fetchone()
        assert row is not None and row["version"] == 8
        async with store._db.execute("PRAGMA index_list(ability_changes)") as cursor:
            indexes = {row["name"] for row in await cursor.fetchall()}
        assert "idx_ability_changes_scope_seq" in indexes
    finally:
        await store.close()


async def test_policy_reset_preserves_cas_and_scope(tmp_path: Path) -> None:
    path = tmp_path / "abilities.sqlite3"
    options = {"operators": frozenset({"deployment"}), "runs": lambda agent: None}
    actor = AccessIdentity("scope-a", "deployment", None, operator=True)
    store = await AbilityAccessStore.open(path, "scope-a", **options)
    other = await AbilityAccessStore.open(path, "scope-b", **options)
    try:
        await store.ensure_agent(actor, "alice")
        assert (await store.permission_policy(actor, "alice")).revision == 0
        policy = PermissionPolicy.model_validate(
            {"rules": [{"id": "git", "match": {"command_prefix": "GIT Status"}, "effect": "ask"}]}
        )
        saved = await store.write_permission_policy(actor, "alice", policy, 0)
        assert saved.policy is not None
        assert saved.policy.rules[0].match.command_prefix == "git status"
        cleared = await store.reset_permission_policy(actor, "alice", saved.revision)
        assert cleared.policy is None and cleared.revision == 2
        with pytest.raises(PermissionPolicyConflictError) as conflict:
            await store.write_permission_policy(actor, "alice", policy, 0)
        assert conflict.value.current == cleared
        assert (await store.write_permission_policy(actor, "alice", policy, 2)).revision == 3
        with pytest.raises(AccessError, match="access_denied"):
            await other.reset_permission_policy(actor, "alice", 3)
    finally:
        await other.close()
        await store.close()
    reader = await AbilityAccessStore.open(path, "scope-a", **options, read_only=True)
    try:
        assert (await reader.permission_policy(actor, "alice")).revision == 3
    finally:
        await reader.close()
