# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""验证冷删除的事务边界、写入隔离和跨进程恢复后的历史身份。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from ghrah.protocol.problem import ProblemCode
from ghrah.protocol.views.core import AgentConfigPatch

from ghrah.ability.access import AbilityAccessStore, AccessError, AccessIdentity
from ghrah.context.manager import ContextManager
from ghrah.core.agents import AgentInstanceStore
from ghrah.core.api.errors import CoreApiError
from ghrah.core.runtime_storage import SqliteRuntimeStorage
from ghrah.core.unit import CoreUnitConfig
from ghrah.core.wiring import build_core_port

AGENT = "a" * 32
OTHER = "b" * 32
TARGET_TABLES = {
    "ability_agents": "id",
    "ability_registrations": "agent",
    "ability_grants": "agent",
    "ability_tools": "agent",
    "permission_policies": "agent",
}


def _relation_counts(db: sqlite3.Connection, scope: str, agent: str) -> list[int]:
    return [
        db.execute(
            f"SELECT COUNT(*) FROM {table} WHERE scope=? AND {key}=?", (scope, agent)
        ).fetchone()[0]
        for table, key in TARGET_TABLES.items()
    ]


async def test_cold_delete_can_retry_and_history_cannot_restore_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relations_path = tmp_path / "abilities.sqlite3"
    chain_path = tmp_path / "action-chains.sqlite3"
    instances_path = tmp_path / "agents.sqlite3"
    operators = frozenset({"deployment"})
    actor = AccessIdentity("project", "deployment", None, operator=True)
    relations = await AbilityAccessStore.open(
        relations_path, "project", operators=operators, runs=lambda _: None
    )
    try:
        await relations.ensure_agent(actor, AGENT)
        await relations.reset_permission_policy(actor, AGENT, 0)
        outsider = AccessIdentity("project", "viewer", None, operator=True)
        with pytest.raises(AccessError, match="access_denied"):
            await relations.retire_agent(outsider, OTHER)
    finally:
        await relations.close()
    with closing(sqlite3.connect(relations_path)) as db, db:
        db.execute("INSERT INTO ability_instances VALUES ('project','shared','digest','/',1)")
        for scope, agent in (("project", AGENT), ("project", OTHER), ("foreign", AGENT)):
            db.execute("INSERT OR IGNORE INTO ability_agents VALUES (?,?,1)", (scope, agent))
            db.execute(
                "INSERT INTO ability_registrations VALUES (?,?,'token','active',1)", (scope, agent)
            )
            db.execute(
                "INSERT INTO ability_grants(scope,agent,alias,instance,members,roots,revision) "
                "VALUES (?,?,'files','shared','[]','[]',1)",
                (scope, agent),
            )
            db.execute(
                "INSERT INTO ability_tools VALUES (?,?,'read','files','read_file',1,1)",
                (scope, agent),
            )
            db.execute(
                "INSERT OR IGNORE INTO permission_policies VALUES (?,?,1,NULL,'now','deployment')",
                (scope, agent),
            )
        db.execute(
            "INSERT INTO ability_changes(scope,agent,revision,reason) "
            "VALUES ('project',?,1,'grant')",
            (AGENT,),
        )
        db.execute(
            "CREATE TRIGGER fail_purge BEFORE DELETE ON permission_policies "
            "BEGIN SELECT RAISE(ABORT, 'relation cleanup blocked'); END"
        )
    instances = AgentInstanceStore(instances_path)
    await instances.start()
    try:
        await instances.save(agent_id=AGENT, name="weekly", config={})
        await instances.save(agent_id=OTHER, name="other", config={})
    finally:
        await instances.close()

    domain = SqliteRuntimeStorage(chain_path, "project")
    messages = await domain.start_messages(start_dispatcher=False)
    try:
        for agent_id in (AGENT, OTHER):
            async with domain.context_backend(None) as backend:
                context = ContextManager(agent_id, persistence=backend)
                await context.persist()
                if agent_id == AGENT:
                    context.begin_iteration()
                    history_node_id = context.commit_iteration().id
                    await context.persist()
        await messages.refresh_agent_ids()
        previous = await messages.send_external(
            sender="operator", recipient_ids=[AGENT], content="before", idempotency_key="before"
        )
        delivery_id = previous.deliveries[0].delivery_id
        await messages.cancel(delivery_id)
    finally:
        await messages.close()
        await domain.aclose()

    def no_core(_):
        pytest.fail("cold delete must not mount Core")

    def build(**kwargs):
        return build_core_port(
            scope_id="project",
            db_path=str(chain_path),
            ability_db_path=str(relations_path),
            config_factory=lambda: CoreUnitConfig(
                project_id="project", agent_instances_path=str(instances_path)
            ),
            **kwargs,
        )

    port = build(unit_factory=no_core)
    try:
        with pytest.raises(CoreApiError, match="relation cleanup blocked"):
            await port.agents.delete_assembly(agent_id=AGENT)
        with closing(sqlite3.connect(relations_path)) as db, db:
            assert _relation_counts(db, "project", AGENT) == [1] * len(TARGET_TABLES)
            db.execute("DROP TRIGGER fail_purge")
        with monkeypatch.context() as patch:

            async def fail_delete(self, agent_id):
                raise OSError("instance cleanup blocked")

            patch.setattr(AgentInstanceStore, "delete", fail_delete)
            with pytest.raises(CoreApiError, match="instance cleanup blocked"):
                await port.agents.delete_assembly(agent_id=AGENT)

        with closing(sqlite3.connect(relations_path)) as db:
            assert _relation_counts(db, "project", AGENT) == [0] * len(TARGET_TABLES)
            assert _relation_counts(db, "project", OTHER) == [1] * len(TARGET_TABLES)
            assert _relation_counts(db, "foreign", AGENT) == [1] * len(TARGET_TABLES)
            assert db.execute("SELECT id FROM ability_instances").fetchall() == [("shared",)]
            assert db.execute("SELECT agent FROM ability_changes").fetchall() == [(AGENT,)]
        with closing(sqlite3.connect(instances_path)) as db:
            assert db.execute("SELECT 1 FROM agent_instances WHERE agent_id=?", (AGENT,)).fetchone()
        for changes in (
            {"kind": "model", "model": {"endpoint_name": "new"}},
            {"kind": "permission.replace", "policy": {"mode": "read_only"}},
        ):
            patch = AgentConfigPatch.model_validate({**changes, "expected_revision": 0})
            with pytest.raises(CoreApiError) as error:
                await port.agents.update_config(agent_id=AGENT, change=patch)
            assert error.value.problem.code is ProblemCode.NOT_FOUND
    finally:
        await port.aclose()
    port = build(unit_factory=no_core)
    try:
        await port.agents.delete_assembly(agent_id=AGENT)
        await port.agents.delete_assembly(agent_id=AGENT)
        with closing(sqlite3.connect(instances_path)) as db:
            assert db.execute("SELECT agent_id FROM agent_instances").fetchall() == [(OTHER,)]
        assert (await port.sessions.catalog(agent_id=AGENT)).sessions
        assert await port.nodes.get(agent_id=AGENT, node_id=history_node_id)
        with pytest.raises(CoreApiError) as error:
            await port.agents.config(agent_id=AGENT)
        assert error.value.problem.code is ProblemCode.NOT_FOUND
    finally:
        await port.aclose()

    port = build()
    try:
        await port.agents.list()
        manager = port._registry.message_manager()
        assert manager.agent_ids == frozenset({OTHER})
        with pytest.raises(ValueError, match="Unknown agent ID"):
            await manager.send_external(
                sender="operator", recipient_ids=[AGENT], content="after", idempotency_key="after"
            )
        with pytest.raises(ValueError, match="Unknown agent ID"):
            await manager.retry(delivery_id)
        assert await manager.send_external(
            sender="operator", recipient_ids=[OTHER], content="ok", idempotency_key="other"
        )
    finally:
        await port.aclose()


async def test_cold_delete_cannot_take_ownership_from_active_runtime(tmp_path: Path) -> None:
    chain_path = tmp_path / "action-chains.sqlite3"
    relations_path = tmp_path / "abilities.sqlite3"
    domain = SqliteRuntimeStorage(chain_path, "project")
    manager = await domain.start_messages(start_dispatcher=False)
    port = build_core_port(
        scope_id="project", db_path=str(chain_path), ability_db_path=str(relations_path)
    )
    try:
        with pytest.raises(CoreApiError, match="active manager"):
            await port.agents.delete_assembly(agent_id=AGENT)
        assert not relations_path.exists()
    finally:
        await port.aclose()
        await manager.close()
        await domain.aclose()
