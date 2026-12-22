import json
from contextlib import closing

from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.core import open_core
from ghrah.legacy.persistence.schema import SCHEMA_VERSION

ROW_COLUMNS = [
    ("agent_id", "TEXT", 0, None, 1),
    ("name", "TEXT", 1, None, 0),
    ("config", "TEXT", 1, None, 0),
    ("members", "TEXT", 1, None, 0),
    ("surface", "TEXT", 0, None, 0),
    ("mcp_refs", "TEXT", 1, "'[]'", 0),
    ("incarnation_id", "TEXT", 0, None, 0),
    ("created_at", "TEXT", 1, None, 0),
    ("updated_at", "TEXT", 1, None, 0),
]


def snapshot(core, agent_id):
    row = core.agents._db.execute(
        "SELECT * FROM agent_instances WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    assert row is not None
    return row, json.loads(row["config"]), json.loads(row["members"])


def test_creation_persists_original_instance_model_without_normalized_fields(tmp_path):
    request = {
        "name": "资料助手",
        "request_id": "1" * 32,
        "system_prompt": "先查证",
        "communication_timeout": 42.5,
        "model_options": {"temperature": 0.2, "max_output_tokens": 2048},
        "abilities": [
            {
                "package": "ghrah.core",
                "member": "branch_info",
                "version": "0.1.0",
                "kind": "operation",
            }
        ],
    }
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        db = core.agents._db
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        info = db.execute("PRAGMA table_info(agent_instances)").fetchall()
        assert [tuple(row) for row in info] == [
            (cid, *rest) for cid, rest in enumerate(ROW_COLUMNS)
        ]
        assert tuple(db.execute("SELECT * FROM agent_schema_versions").fetchone()) == (
            "agent_instance_store",
            1,
        )
        management = AgentManagement(core, library)
        receipt, created = management.create("host", **request)
        agent_id = receipt["agent_id"]
        row, config, members = snapshot(core, agent_id)
        assert created is True
        assert row["name"] == "资料助手"
        assert set(config) == {
            "agent_id",
            "cluster_context_injection",
            "communication_timeout",
            "context",
            "description",
            "endpoint_name",
            "environment_context_injection",
            "max_iterations",
            "model_overrides",
            "name",
            "system_prompt",
            "window",
            "workspace_root",
        }
        assert config["agent_id"] == agent_id
        assert config["name"] == "资料助手"
        assert config["system_prompt"] == "先查证"
        assert config["communication_timeout"] == 42.5
        assert config["model_overrides"] == {
            "extra_params": {},
            "max_tokens": 2048,
            "temperature": 0.2,
            "top_k": None,
            "top_p": None,
        }
        assert row["created_at"] == row["updated_at"]
        assert json.loads(row["mcp_refs"]) == []
        member = next(item for item in members if item["member"] == "ghrah.core.branch_info")
        assert member["namespace"] == "ghrah"
        assert member["name"] == "core"
        assert member["version"] == "0.1.0"
        assert member["type"] == "operation"
        assert member["ability_type"] == "kernel"
        assert member["axes"]["visible"] is True
        assert member["axes"]["bind"] is True
        assert "branch_info" in member["axes"]["tools"]
        assert member["data"]
        # 运行器只依赖实例成员池，不需要独立的授权或工具绑定索引表。
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('ability_grants', 'tool_bindings')"
        ).fetchall()
        manager_view = snapshot(core, agent_id)[1]
        assert manager_view["name"] == "资料助手"
        assert all("axes" in item for item in snapshot(core, agent_id)[2])


def test_snapshot_tracks_config_bindings_replay_and_retirement(tmp_path):
    request = {
        "name": "普通",
        "request_id": "2" * 32,
        "abilities": [
            {
                "package": "ghrah.core",
                "member": "branch_info",
                "version": "0.1.0",
                "kind": "operation",
            }
        ],
    }
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        receipt, _ = management.create("host", **request)
        agent_id = receipt["agent_id"]
        db = core.agents._db
        created = db.execute(
            "SELECT created_at FROM agent_instances WHERE agent_id = ?", (agent_id,)
        ).fetchone()[0]
        assert management.create("host", **request) == (receipt, False)
        row, config, members = snapshot(core, agent_id)
        assert row["created_at"] == created
        assert config["system_prompt"] == ""
        assert [m["member"] for m in members].count("ghrah.core.branch_info") == 1
        assert core.abilities.binding_snapshot(agent_id)["bindings"][0]["name"] == "branch_info"

        info = ToolRef("ghrah.core", "0.1.0", "branch_info")
        core.abilities.bind(agent_id, "info", info)
        assert snapshot(core, agent_id)[2][0]["axes"]["bind"] is True
        core.abilities.unbind(agent_id, "info")
        assert snapshot(core, agent_id)[2][0]["axes"]["bind"] is True
        assert core.abilities.bindings(agent_id, info) == ("branch_info",)
        assert core.abilities.unbind(agent_id, "branch_info")
        assert core.abilities.explain(agent_id, info).allowed
        assert core.abilities.binding_snapshot(agent_id)["bindings"] == []
        core.abilities.grant(agent_id, info)
        core.abilities.bind(agent_id, "lookup", info)
        assert snapshot(core, agent_id)[2][0]["axes"]["bind"] is True
        assert core.abilities.binding_snapshot(agent_id)["bindings"][0]["name"] == "lookup"
        assert snapshot(core, agent_id)[1] == config

        core.agents.update_config(
            agent_id,
            expected_revision=0,
            model_endpoint="endpoint-new",
            system_prompt="更新提示词",
            max_iterations=12,
            communication_timeout=66.0,
            model_options={"temperature": 0.7, "top_k": 4},
        )
        updated = snapshot(core, agent_id)[1]
        assert updated["name"] == "普通"
        assert updated["endpoint_name"] == "endpoint-new"
        assert updated["system_prompt"] == "更新提示词"
        assert updated["max_iterations"] == 12
        assert updated["communication_timeout"] == 66.0
        assert updated["model_overrides"] == {
            "extra_params": {},
            "max_tokens": None,
            "temperature": 0.7,
            "top_k": 4,
            "top_p": None,
        }
        assert snapshot(core, agent_id)[2][0]["data"] == members[0]["data"]
        assert snapshot(core, agent_id)[0]["updated_at"] >= created

        core.abilities.revoke(agent_id, ToolRef("ghrah.core", "0.1.0", "branch_info"))
        assert snapshot(core, agent_id)[2][0]["axes"]["bind"] is False
        assert core.agents.retire(agent_id, finish=False)
        assert snapshot(core, agent_id)[0]["agent_id"] == agent_id
        assert core.agents.retire(agent_id, finish=True)
        assert (
            db.execute("SELECT 1 FROM agent_instances WHERE agent_id = ?", (agent_id,)).fetchone()
            is None
        )
