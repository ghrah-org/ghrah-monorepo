import sqlite3
from contextlib import closing
from dataclasses import asdict, replace

import pytest
from ghrah.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.ability.system_entries import EXECUTE_TOOL
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.model_usage import MeteredReply
from ghrah.agents.turn_executor import TurnSignal
from ghrah.agents.turn_state import ExecutionCheckpoint, ToolCall, ToolResult
from ghrah.chat.actor import Message
from ghrah.communication.records import TurnControlCommand
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.persistence.action_chain_schema import (
    CONTROLLED_ACTION_CHAIN_TRIGGERS,
    SUMMARIZED_ACTION_CHAIN_SCHEMA,
    action_node_table,
)
from ghrah.persistence.schema import SCHEMA_VERSION

CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")
FIRST = ToolRef("example.tools", "1.0", "example")
SECOND = replace(FIRST, version="2.0")


def _register(core, ref, field):
    spec = ToolSpec(ref.member, field, {"type": "object", "required": [field]})
    core.abilities.catalog.install(AbilityPackage(ref.package, ref.version, (spec,)))


def _scope(core, agent, name):
    session_id = core.contexts.create(agent, name, name)[0]["session_id"]
    target = core.messages.default_target(agent, session_id)
    return (agent, session_id, target.branch_id), target


def _use_v23_node_storage(path):
    """在迁移用例里以 v23 的真实 DDL 重建节点存储。"""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("DROP TRIGGER action_chain_settle_turn")
        db.execute("DROP TABLE action_chain_turn_origins")
        db.execute(
            action_node_table(
                "old_nodes",
                configurable=True,
                controlled=True,
                summarized=True,
            )
        )
        db.execute("INSERT INTO old_nodes SELECT * FROM action_chain_nodes")
        db.execute("DROP TABLE action_chain_nodes")
        db.execute("ALTER TABLE old_nodes RENAME TO action_chain_nodes")
        for statement in (*SUMMARIZED_ACTION_CHAIN_SCHEMA[2:], *CONTROLLED_ACTION_CHAIN_TRIGGERS):
            db.execute(statement)
        db.execute("PRAGMA user_version = 23")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("migrate", [False, True], ids=["current", "v23-upgrade"])
async def test_resumed_claim_keeps_first_schema_and_rechecks_replaced_binding(tmp_path, migrate):
    database = tmp_path / "core.db"

    async def dispatch(_run, _arguments):
        raise AssertionError("已撤权的轮次不得调用任何版本")

    def attach_tools(core):
        core.abilities.replace_package_members(
            {FIRST: dispatch, SECOND: dispatch},
            (),
            conversations=(CONVERSATION,),
            readonly=(FIRST, SECOND),
        )

    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        for ref, field in ((FIRST, "old_input"), (SECOND, "new_input"), (CONVERSATION, "text")):
            _register(core, ref, field)
        attach_tools(core)
        agent = core.agents.create("Agent", "worker").agent_id
        scope, target = _scope(core, agent, "session")
        for ref in (CONVERSATION, FIRST, SECOND):
            core.abilities.grant(agent, ref)
        binding = core.abilities.bind(agent, "example", FIRST)
        run = core.agents.attach_run(agent, "first-run")
        core.messages.accept_external("viewer", target, Submission("first", "开始"))
        original = core.claim_work(run, SlotLimits())
        assert original.tool_policy.managed == (binding,)
        assert original.tool_policy.direct_targets[0].effect == "read"
        delivery = original.turn.delivery
        command = TurnControlCommand(
            target.branch_id,
            original.turn.turn_id,
            delivery.delivery_id,
            delivery.execution_generation,
            "pause",
            run.instance_id,
        )
        core.messages.controls.request(agent, command, "hard")
        core.messages.controls.suspend(
            original,
            core.action_chains.head(original.turn),
            ExecutionCheckpoint([Message("user", "开始")]),
        )
        core.abilities.revoke(agent, FIRST)
        new_binding = core.abilities.bind(agent, "example", SECOND)
        assert new_binding.binding_id != binding.binding_id

    with closing(sqlite3.connect(database)) as db:
        prior_policy = db.execute("SELECT * FROM turn_tool_snapshots").fetchall()
        prior_nodes = db.execute("SELECT * FROM action_chain_nodes ORDER BY sequence").fetchall()
    if migrate:
        _use_v23_node_storage(database)

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, tools, call_id):
            assert tuple(tools) == (binding,)
            if isinstance(inputs[-1], Message):
                return MeteredReply(
                    call_id,
                    "endpoint",
                    "model",
                    None,
                    None,
                    None,
                    (ToolCall("attempt", "example", {"old_input": "value"}),),
                )
            assert inputs[-1] == ToolResult("attempt", {"error": "ABILITY_DENIED"})
            return "旧调用已拒绝"

    with open_core(database) as core:
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
            assert db.execute("SELECT * FROM turn_tool_snapshots").fetchall() == prior_policy
            assert (
                db.execute("SELECT * FROM action_chain_nodes ORDER BY sequence").fetchall()
                == prior_nodes
            )
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        attach_tools(core)
        run = core.agents.attach_run(agent, "next-run")
        core.messages.controls.request(
            agent, replace(command, request_id="resume", instance_id=None), "resume"
        )
        resumed = core.claim_work(run, SlotLimits())
        assert resumed.tool_policy == original.tool_policy
        snapshot = core.contexts.configuration(*scope)
        assert snapshot["last_claim"]["declarations"][0]["binding_id"] == binding.binding_id
        assert snapshot["tools"][0]["binding_id"] == new_binding.binding_id
        assert (await core.run_claim(resumed, Model(), TurnSignal())).reply.text == "旧调用已拒绝"
        core.messages.accept_external("viewer", target, Submission("next", "重新领取"))
        next_claim = core.claim_work(run, SlotLimits())
        assert next_claim.tool_policy.managed == (new_binding,)
        model = Model()
        model.supports_tool_calls = False
        interrupted = await core.run_claim(next_claim, model, TurnSignal())
        assert interrupted.delivery.error == "MODEL_CONFIGURATION_UNAVAILABLE"


def test_legacy_empty_policy_and_branch_aliases_are_local_to_override(tmp_path):
    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("Agent", "worker").agent_id
        old_scope, _ = _scope(core, agent, "old-session")
        _register(core, FIRST, "value")
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE session_configuration_seeds SET configuration = "
            "json_remove(configuration, '$.tool_mode')"
        )
        db.execute(
            "UPDATE branch_configuration_snapshots SET format_version = 1, configuration = "
            "json_remove(configuration, '$.tool_mode')"
        )
        db.execute("DROP TABLE turn_tool_snapshots")
        db.execute("ALTER TABLE tool_bindings DROP COLUMN agent_default")
        db.execute("PRAGMA user_version = 22")
    with open_core(database) as core:
        core.abilities.replace_package_members({}, (), managed_declarations=(FIRST,))
        core.abilities.grant(agent, FIRST)
        default = core.abilities.bind(agent, "example", FIRST)
        inherit_scope, _ = _scope(core, agent, "new-session")
        old = core.contexts.configuration(*old_scope)
        assert old["configuration"]["tool_mode"] == "override"
        assert not any(row["declared"] for row in old["tools"])
        override, _ = core.contexts.configure(
            *old_scope,
            old["head_node_id"],
            old["configuration"],
            "choose",
            tool_selection=[{"ref": asdict(FIRST), "name": "local"}],
        )
        [pin] = override["configuration"]["bindings"]
        assert pin["name"] == "local"
        inherited = core.contexts.configuration(*inherit_scope)
        assert inherited["configuration"]["tool_mode"] == "inherit"
        assert [row["binding_id"] for row in inherited["tools"] if row["declared"]] == [
            default.binding_id
        ]
        assert core.abilities.bind(agent, "local", FIRST).binding_id == pin["binding_id"]
        inherited = core.contexts.configuration(*inherit_scope)
        assert [row["name"] for row in inherited["tools"] if row["declared"]] == [
            "example",
            "local",
        ]
        restored, _ = core.contexts.configure(
            *old_scope,
            override["head_node_id"],
            {**override["configuration"], "tool_mode": "inherit", "bindings": []},
            "inherit-defaults",
        )
        assert restored["configuration"]["bindings"] == []
        assert [
            row["name"]
            for row in core.contexts.configuration(*old_scope)["tools"]
            if row["declared"]
        ] == ["example", "local"]


def test_explicit_empty_with_dispatch_scope_is_exclusive_but_text_only_is_shared(tmp_path):
    async def execute(_run, _arguments):
        raise AssertionError("此测试只验证领取范围")

    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        for ref in (FIRST, EXECUTE_TOOL):
            _register(core, ref, "target")
        core.abilities.replace_package_members(
            {FIRST: execute, EXECUTE_TOOL: execute},
            (),
            managed_effects=(FIRST,),
            readonly=(EXECUTE_TOOL,),
        )
        agent = core.agents.create("Agent", "worker").agent_id
        explicit_scope, explicit_target = _scope(core, agent, "explicit")
        plain_scope, plain_target = _scope(core, agent, "plain")
        for ref in (FIRST, EXECUTE_TOOL):
            core.abilities.grant(agent, ref)
        for scope, mode in ((explicit_scope, "override"), (plain_scope, "text_only")):
            before = core.contexts.configuration(*scope)
            core.contexts.configure(
                *scope, before["head_node_id"], {**before["configuration"], "tool_mode": mode}, mode
            )
        run = core.agents.attach_run(agent, "run")
        slots = SlotLimits(default=2)
        core.messages.accept_external("viewer", plain_target, Submission("plain", "纯文本"))
        core.messages.accept_external("viewer", explicit_target, Submission("effect", "有作用"))
        plain = core.claim_work(run, slots)
        assert plain.tool_policy.reason == "text_only_policy"
        assert not plain.turn.delivery.exclusive and not plain.tool_policy.managed
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_wait")
        assert core.claim_work(run, slots) is None
        core.messages.complete(plain, "完成")
        explicit = core.claim_work(run, slots)
        assert explicit.tool_policy.reason == "on_demand_scope"
        assert explicit.turn.delivery.exclusive
        assert [tool.ref for tool in explicit.tool_policy.managed] == [EXECUTE_TOOL]
        assert [
            (target.ref, target.effect) for target in explicit.tool_policy.on_demand_targets
        ] == [(FIRST, "effect")]
