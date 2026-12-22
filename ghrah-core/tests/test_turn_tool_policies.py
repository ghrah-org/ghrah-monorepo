import asyncio
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace

from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.ability.system_entries import EXECUTE_TOOL
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import BranchTarget, TurnControlCommand
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.persistence.schema import SCHEMA_VERSION

CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")
FIRST = ToolRef("example.tools", "1.0", "example")
SECOND = replace(FIRST, version="2.0")


def _register(core, ref, field):
    spec = ToolSpec(ref.member, field, {"type": "object", "required": [field]})
    core.abilities.catalog.install(AbilityPackage(ref.package, ref.version, (spec,)))


def _scope(core, agent, name):
    branch_id = core.contexts.create_branch(agent, name, name)[0]["branch_id"]
    target = BranchTarget(agent, branch_id)
    return (agent, branch_id), target


async def test_resumed_claim_keeps_first_schema_and_rechecks_replaced_binding(tmp_path):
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
        signal = TurnSignal()
        frozen = []

        class PausingModel:
            managed_tool_calls = supports_tool_calls = supports_conversation = True

            async def step_for_turn(self, inputs, tools, call_id):
                assert tuple(tools) == (binding,)
                frozen.append(core.messages.processing_claim(run).tool_policy)
                core.messages.controls.request(agent, command, "hard")
                signal.hard_pause()
                await asyncio.sleep(0)

        assert (await core.run_claim(original, PausingModel(), signal)).delivery.state == "paused"
        core.abilities.revoke(agent, FIRST)
        new_binding = core.abilities.bind(agent, "example", SECOND)
        assert new_binding.binding_id != binding.binding_id

    with closing(sqlite3.connect(database)) as db:
        prior_policy = db.execute("SELECT * FROM turn_tool_snapshots").fetchall()
        prior_nodes = db.execute("SELECT * FROM action_chain_nodes ORDER BY sequence").fetchall()

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, tools, call_id):
            if isinstance(inputs[-1], Message):
                assert tuple(tools) == (binding,)
                return MeteredReply(
                    call_id,
                    "endpoint",
                    "model",
                    None,
                    None,
                    None,
                    (ToolCall("attempt", "example", {"old_input": "value"}),),
                )
            assert tuple(tools) == (new_binding,)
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
        assert frozen == [resumed.tool_policy]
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


def test_branch_aliases_are_local_to_override(tmp_path):
    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("Agent", "worker").agent_id
        old_scope, _ = _scope(core, agent, "old-session")
        _register(core, FIRST, "value")
    with open_core(database) as core:
        core.abilities.replace_package_members({}, (), managed_declarations=(FIRST,))
        core.abilities.grant(agent, FIRST)
        default = core.abilities.bind(agent, "example", FIRST)
        inherit_scope, _ = _scope(core, agent, "new-session")
        old = core.contexts.configuration(*old_scope)
        assert old["configuration"]["tool_mode"] == "inherit"
        override, _ = core.contexts.configure(
            *old_scope,
            old["head_node_id"],
            {**old["configuration"], "tool_mode": "override"},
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


async def test_prepare_capabilities_before_refresh_and_each_step_rereads_bindings(tmp_path):
    observed = []

    async def dispatch(_run, arguments):
        observed.append(arguments)
        core.abilities.revoke(agent, FIRST)
        core.abilities.grant(agent, SECOND)
        core.abilities.bind(agent, "example", SECOND)
        return {"value": "ok"}

    class Model:
        managed_tool_calls = supports_conversation = True
        supports_tool_calls = False

        def __init__(self):
            self.calls = []
            self.prepared = 0

        async def prepare(self, expected):
            self.prepared += 1
            self.supports_tool_calls = True
            return "prepared-revision"

        async def step_for_turn(self, inputs, tools, call_id):
            self.calls.append([tool.ref for tool in tools])
            if isinstance(inputs[-1], Message):
                return MeteredReply(
                    call_id,
                    "endpoint",
                    "model",
                    None,
                    None,
                    None,
                    (ToolCall("call", "example", {"value": "first"}),),
                )
            assert inputs[-1] == ToolResult("call", {"value": "ok"})
            return "已完成"

    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        core.abilities.replace_package_members(
            {FIRST: dispatch, SECOND: dispatch},
            (),
            conversations=(CONVERSATION,),
            readonly=(FIRST, SECOND),
        )
        for ref, field in ((FIRST, "value"), (SECOND, "value"), (CONVERSATION, "text")):
            _register(core, ref, field)
        agent = core.agents.create("Agent", "worker").agent_id
        _, target = _scope(core, agent, "session")
        for ref in (CONVERSATION, FIRST):
            core.abilities.grant(agent, ref)
        core.abilities.bind(agent, "example", FIRST)
        run = core.agents.attach_run(agent, "run")
        core.messages.accept_external("viewer", target, Submission("first", "开始"))
        claim = core.claim_next(run, SlotLimits())
        model = Model()
        result = await core.run_claim(claim, model, TurnSignal())
        assert result.reply.text == "已完成"
        assert model.prepared == 2
        assert model.calls == [[FIRST], [SECOND]]
        assert observed == [{"value": "first"}]
        assert core.abilities.binding_snapshot(agent)["bindings"][-1]["ref"] == asdict(SECOND)
