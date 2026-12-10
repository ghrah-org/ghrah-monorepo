import sqlite3
from contextlib import closing
from dataclasses import asdict, replace

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate
from ghrah.communication.records import BranchTarget
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError


def test_branch_tool_configuration_rejects_new_conflicts_and_preserves_historical_reads(tmp_path):
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        context, _ = core.contexts.create(agent, "工作上下文", "create")
        session_id = context["session_id"]
        (branch,) = core.action_chains.branches(agent, session_id)
        scope = (agent, session_id, branch.branch_id)
        ref = ToolRef("ghrah.core", "0.1.0", "session_info")
        core.abilities.grant(agent, ref)
        with pytest.raises(CoreError) as invalid_name:
            core.abilities.bind(agent, "session.info", ref)
        assert invalid_name.value.code == "INVALID_TOOL_NAME"
        core.abilities.bind(agent, "session_info", ref)

        initial = core.contexts.configuration(*scope)
        assert initial["tools"][0]["reason"] == "TOOL_NOT_SELECTED"
        binding = {"name": "session_info", "ref": asdict(ref)}
        with pytest.raises(CoreError, match="ABILITY_NOT_SELECTED") as invalid_config:
            core.contexts.configure(
                *scope,
                initial["head_node_id"],
                {**initial["configuration"], "bindings": [binding]},
                "bad-selection",
            )
        assert invalid_config.value.code == "INVALID_TOOL_SELECTION"
        assert core.contexts.configuration(*scope) == initial

        selected = {**initial["configuration"], "abilities": [asdict(ref)], "bindings": [binding]}
        wrong_ref = asdict(ToolRef("ghrah.core", "0.2.0", "session_info"))
        with pytest.raises(CoreError, match="BINDING_MISMATCH"):
            core.contexts.configure(
                *scope,
                initial["head_node_id"],
                {
                    **selected,
                    "abilities": [wrong_ref],
                    "bindings": [{**binding, "ref": wrong_ref}],
                },
                "wrong-version",
            )
        saved, _ = core.contexts.configure(*scope, initial["head_node_id"], selected, "select")
        assert core.contexts.configuration(*scope)["tools"][0]["declared"]
        core.abilities.revoke(agent, ref)
        revoked = core.contexts.configuration(*scope)
        assert revoked["configuration"] == selected
        assert revoked["tools"][0]["reason"] == "BINDING_UNAVAILABLE"
        _, changed = core.contexts.configure(
            *scope, saved["head_node_id"], {**selected, "system_prompt": "改提示词"}, "prompt"
        )
        assert changed
        assert core.contexts.configuration(*scope)["tools"] == revoked["tools"]


def test_reopen_replaces_old_session_seed_trigger_without_changing_data_version(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("Agent", "worker").agent_id
    with closing(sqlite3.connect(path)) as db, db:
        version = db.execute("PRAGMA user_version").fetchone()
        db.execute("DROP TRIGGER seed_session_configuration")
        db.execute("""
            CREATE TRIGGER seed_session_configuration AFTER INSERT ON sessions
            BEGIN
                SELECT 1;
            END
        """)

    with open_core(path) as core:
        context, _ = core.contexts.create(agent, "新上下文", "session")
        session = context["session_id"]
        (branch,) = core.action_chains.branches(agent, session)
        snapshot = core.contexts.configuration(agent, session, branch.branch_id)
        configuration = snapshot["configuration"]
        assert configuration["abilities"] == configuration["bindings"] == []
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == version
        schema = db.execute("PRAGMA schema_version").fetchone()
    with open_core(path), closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA schema_version").fetchone() == schema


async def test_branch_configuration_has_its_own_history_and_model_inputs(tmp_path):
    path = tmp_path / "core.db"
    prompts = []

    class Model:
        supports_conversation = True

        async def step(self, inputs, tools):
            assert not tools
            prompts.append(inputs[0].text)
            return "已完成"

    with (
        open_core(path, templates=(AgentTemplate("worker", "original", "原提示词"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        core.abilities.grant(agent, ToolRef("ghrah.core", "0.1.0", "conversation"))
        context, _ = core.contexts.create(agent, "工作上下文", "create")
        session = context["session_id"]
        (main,) = core.action_chains.branches(agent, session)
        scope = (agent, session, main.branch_id)
        initial = core.contexts.configuration(*scope)
        assert initial["origin"] == "default"
        assert initial["configuration"]["abilities"][0]["member"] == "conversation"
        settings = {
            **initial["configuration"],
            "system_prompt": "新提示词",
            "model_endpoint": "new-endpoint",
            "max_iterations": 3,
        }
        args = (*scope, main.head_node_id, settings, "update")
        saved, changed = core.contexts.configure(*args)
        assert changed and saved["configuration"] == settings
        assert core.contexts.configure(*args) == (saved, False)
        with pytest.raises(CoreError) as stale:
            core.contexts.configure(*args[:-1], "new-key")
        assert stale.value.code == "BRANCH_HEAD_CONFLICT"

        fork, _ = core.contexts.fork(*scope, main.head_node_id, "历史分支", "fork")
        fork_scope = (agent, session, fork["branch_id"])
        assert core.contexts.configuration(*fork_scope)["configuration"] == initial["configuration"]
        recent, _ = core.contexts.fork(*scope, saved["head_node_id"], "新修订分支", "recent")
        assert (
            core.contexts.configuration(agent, session, recent["branch_id"])["configuration"]
            == settings
        )
        core.agents.update_config(
            agent, expected_revision=0, model_endpoint="future", system_prompt="以后创建"
        )
        future, _ = core.contexts.create(agent, "之后创建", "future")
        (future_branch,) = core.action_chains.branches(agent, future["session_id"])
        assert (
            core.contexts.configuration(agent, future["session_id"], future_branch.branch_id)[
                "configuration"
            ]["model_endpoint"]
            == "future"
        )

        run = core.agents.attach_run(agent, "instance")
        for key, branch_id in (("main", main.branch_id), ("fork", fork["branch_id"])):
            core.messages.accept_external_many(
                "viewer", (BranchTarget(agent, branch_id),), Submission(key, key)
            )
            assert (await core.run_next(run, Model())).reply.text == "已完成"
        assert prompts == ["新提示词", "原提示词"]
        latest_main = core.contexts.configuration(*scope)
        assert latest_main["source_node_id"] == saved["head_node_id"]
        assert latest_main["head_node_id"] != saved["head_node_id"]

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM branch_configuration_snapshots")
    with open_core(path) as core:
        assert core.contexts.configuration(*scope) == latest_main
        assert core.contexts.configuration(*fork_scope)["configuration"] == initial["configuration"]
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM branch_configuration_snapshots").fetchone() == (
                2,
            )


def test_old_generation_cannot_write_or_cancel_same_turn_in_same_instance(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("Agent", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        target = core.messages.default_target(agent, session.session_id)
        run = core.agents.attach_run(agent, "instance")
        core.messages.accept_external_many("viewer", (target,), Submission("input", "消息"))
        first = core.messages.claim(run)
        assert first.turn.delivery.execution_generation == 1
        assert core.messages.processing_claim(run) == first
        current = core.contexts.configuration(agent, session.session_id, target.branch_id)
        with pytest.raises(CoreError) as busy:
            core.contexts.configure(
                agent,
                session.session_id,
                target.branch_id,
                current["head_node_id"],
                {**current["configuration"], "system_prompt": "并发修改"},
                "change",
            )
        assert busy.value.code == "CONTEXT_BUSY"

        # 模拟重新领取推进代次，轮次控制暂不对外开放。
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "UPDATE deliveries SET execution_generation = 2 WHERE delivery_id = ?",
                (first.turn.delivery.delivery_id,),
            )
        for rejected in (
            lambda: core.messages.complete(first, "旧回复"),
            lambda: core.messages.fail(first, "MODEL_FAILED"),
            lambda: core.messages.abort_claim(first),
            lambda: core.action_chains.step(first, "model_replied"),
            lambda: core.messages.send_from(first, (target,), Submission("old", "旧发信")),
        ):
            with pytest.raises(CoreError) as stale:
                rejected()
            assert stale.value.code == "STALE_DELIVERY"
        second = core.messages.processing_claim(run)
        assert second == replace(
            first,
            turn=replace(first.turn, delivery=replace(first.turn.delivery, execution_generation=2)),
        )
        assert core.messages.complete(second, "新回复").reply.text == "新回复"
        assert (
            core.action_chains.history(agent, session.session_id, target.branch_id)[
                0
            ].execution_generation
            == 2
        )
