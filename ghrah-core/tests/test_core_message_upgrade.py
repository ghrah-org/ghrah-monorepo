import sqlite3
from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah.persistence.database import APPLICATION_ID
from ghrah.persistence.schema import SCHEMA_VERSION
from ghrah_core.project_runtime.project_agents import ProjectAgents


@pytest.mark.parametrize("version", [1, 27, SCHEMA_VERSION - 1])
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


def test_agent_configuration_upgrade_is_atomic_and_keeps_pending_work(tmp_path):
    database = tmp_path / "managed.sqlite3"
    request = dict(
        request_id="1" * 32,
        project_id="2" * 32,
        template_id="3" * 32,
        template_revision=9,
        model_endpoint="demo",
        system_prompt="原提示词",
        max_iterations=7,
        communication_timeout=13,
        abilities=[
            dict(package="ghrah.core", version="0.1.0", member="branch_info", kind="operation")
        ],
    )
    with (
        open_core(database, templates=(AgentTemplate("default"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        agent = ProjectAgents(core, library).create(**request).value["agent_id"]
        core.abilities.revoke(agent, ToolRef("ghrah.core", "0.1.0", "branch_info"))
        target = core.messages.default_target(agent)
        turn = core.messages.accept_external("sender", target, Submission("queued", "待办")).turn
        standalone = core.agents.create("普通", "default").agent_id

    # 只还原 v35 与当前版本不同的表，模拟升级中断后再次打开同一目录。
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("""
            ALTER TABLE project_agent_sources RENAME TO project_links;
            CREATE TABLE project_agent_sources (
                agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
                project_id TEXT NOT NULL, request_id TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL, template_revision INTEGER NOT NULL,
                max_iterations INTEGER NOT NULL, communication_timeout REAL NOT NULL
            );
            INSERT INTO project_agent_sources
            SELECT agent_id, project_id, request_id, fingerprint, template_revision,
                   max_iterations, communication_timeout
            FROM project_links JOIN agent_creations USING (agent_id) JOIN agents USING (agent_id);
            DROP TABLE project_links;
            DROP TABLE agent_creations;
            ALTER TABLE agents DROP COLUMN max_iterations;
            ALTER TABLE agents DROP COLUMN communication_timeout;
            PRAGMA user_version = 35;
            CREATE TRIGGER fail_upgrade BEFORE UPDATE ON agents
            BEGIN SELECT RAISE(ABORT, 'simulated failure'); END;
        """)
    with pytest.raises(ValueError), open_core(database):
        pytest.fail("升级被中断时不能继续启动")
    with closing(sqlite3.connect(database)) as db, db:
        assert db.execute("PRAGMA user_version").fetchone() == (35,)
        assert "max_iterations" not in {row[1] for row in db.execute("PRAGMA table_info(agents)")}
        assert db.execute("SELECT max_iterations FROM project_agent_sources").fetchone() == (7,)
        db.execute("DROP TRIGGER fail_upgrade")

    with open_core(database) as core, closing(AbilityLibrary(core, None, core_tools)) as library:
        api = ProjectAgents(core, library)
        replay = api.create(**request)
        assert replay.reported_effect == "NO_EFFECT" and replay.value["agent_id"] == agent
        assert not core.abilities.granted_members(agent)
        assert core.messages.default_target(agent) == target
        assert core.messages.turn(agent, turn.turn_id).delivery == turn.delivery
        assert core.agents.get(standalone).max_iterations == -1
        assert core.agents.get(standalone).communication_timeout == 300
        assert (
            api.get(project_id=request["project_id"], agent_id=agent).value["template_revision"]
            == 9
        )
        with pytest.raises(CoreError, match="没有可管理的 Agent"):
            core.agents.require_owner("operator", agent)
        branch, _ = core.contexts.create_branch(agent, "升级后", "branch")
        for branch_id in (target.branch_id, branch["branch_id"]):
            cfg = core.contexts.configuration_snapshot(agent, branch_id)["configuration"]
            assert (cfg["max_iterations"], cfg["communication_timeout"]) == (7, 13)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
