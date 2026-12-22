import json
import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import (
    BIND_MEMBER,
    END_TASK,
    EXECUTE_TOOL,
    RECALL_CONTEXT,
    UNBIND_MEMBER,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core

CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")
INFO = ToolRef("ghrah.core", "0.1.0", "branch_info")


class Model:
    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(self, calls, declared, results, next_tools, during=None):
        self.during = during
        self.next_tools = next_tools
        self.calls, self.declared, self.results = calls, declared, results
        self.steps = 0

    async def step_for_turn(self, inputs, tools, call_id):
        self.steps += 1
        assert {tool.name for tool in tools} == (
            self.declared if self.steps == 1 else self.next_tools
        )
        if isinstance(inputs[-1], Message):
            if self.during:
                self.during()
            return MeteredReply(call_id, "test", "model", None, None, None, self.calls)
        assert self.results is not None
        current = inputs[-len(self.calls) :]
        assert all(isinstance(item, ToolResult) for item in current)
        assert {item.call_id: item.value for item in current} == self.results
        return "已结算"


async def test_default_binding_actions_take_effect_on_next_inherited_iteration(tmp_path):
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (CONVERSATION, INFO, BIND_MEMBER, EXECUTE_TOOL):
            core.abilities.grant(agent, ref)
        session = core.contexts.create_branch(agent, "继承分支", "create")[0]["branch_id"]
        target = BranchTarget(agent, session)
        scope = agent, target.branch_id
        run = core.agents.attach_run(agent, "worker")
        bind = ToolCall("bind", BIND_MEMBER.member, {"ref": asdict(INFO), "name": "inspect"})
        unbind = ToolCall("unbind", UNBIND_MEMBER.member, {"ref": asdict(INFO), "name": "inspect"})
        recursive = ToolCall(
            "recursive",
            EXECUTE_TOOL.member,
            {"ref": asdict(BIND_MEMBER), "arguments": bind.arguments},
        )

        async def next_claim(key):
            core.messages.accept_external("viewer", target, Submission(key, "工具配置"))
            return core.claim_next(run, 1)

        def declared(branch_scope):
            snapshot = core.contexts.configuration(*branch_scope)
            return {item["name"] for item in snapshot["tools"] if item["declared"]}

        claim = await next_claim("bind")
        first = Model(
            (bind, recursive),
            {"bind_member", "execute_tool"},
            {
                "bind": {"name": "inspect", "changed": True},
                "recursive": {"error": "ABILITY_DENIED"},
            },
            {"bind_member", "unbind_member", "execute_tool", "inspect"},
            during=lambda: core.abilities.grant(agent, UNBIND_MEMBER),
        )
        assert (await core.run_claim(claim, first, TurnSignal())).reply.text == "已结算"
        assert declared(scope) == {"bind_member", "unbind_member", "execute_tool", "inspect"}
        bound = core.abilities.binding_snapshot(agent)["bindings"][0]

        initial = core.contexts.configuration(*scope)
        fork, _ = core.contexts.fork(*scope, initial["head_node_id"], "显式分支", "fork")
        fork_scope = agent, fork["branch_id"]
        config = core.contexts.configuration(*fork_scope)
        core.contexts.configure(
            *fork_scope,
            config["head_node_id"],
            {
                **config["configuration"],
                "tool_mode": "override",
                "abilities": [asdict(INFO)],
                "bindings": [bound],
            },
            "override",
        )
        second = Model(
            (unbind,),
            {"bind_member", "unbind_member", "execute_tool", "inspect"},
            {"unbind": {"name": "inspect", "changed": True}},
            {"bind_member", "unbind_member", "execute_tool"},
        )
        assert (
            await core.run_claim(await next_claim("unbind"), second, TurnSignal())
        ).reply.text == "已结算"
        assert core.abilities.binding_snapshot(agent)["bindings"] == []
        assert "inspect" not in declared(scope)
        assert "inspect" in declared(fork_scope)
        assert core.abilities.explain(agent, INFO).allowed

        revoked = await next_claim("revoked")
        model = Model(
            (bind,),
            {"bind_member", "unbind_member", "execute_tool"},
            {"bind": {"error": "ABILITY_DENIED"}},
            {"unbind_member", "execute_tool"},
            during=lambda: core.abilities.revoke(agent, BIND_MEMBER),
        )
        assert (await core.run_claim(revoked, model, TurnSignal())).reply.text == "已结算"
        assert core.abilities.binding_snapshot(agent)["bindings"] == []
        recall = library.member(RECALL_CONTEXT)
        assert recall["requirement"] == "branch_context"
        assert recall["registered"] and not recall["managed_executor_registered"]


@pytest.mark.parametrize("withdraw", [False, True])
async def test_managed_end_task_settles_once_and_skips_remaining_calls(tmp_path, withdraw):
    database = tmp_path / "core.sqlite3"
    with (
        open_core(database, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        refs = (
            (END_TASK, BIND_MEMBER, INFO, CONVERSATION)
            if withdraw
            else (END_TASK, BIND_MEMBER, INFO)
        )
        for ref in refs:
            core.abilities.grant(agent, ref)
        core.abilities.bind(agent, "finish", END_TASK)
        session = core.contexts.create_branch(agent, "终止分支", "create")[0]["branch_id"]
        target = BranchTarget(agent, session)
        run = core.agents.attach_run(agent, "worker")
        pending = core.messages.accept_external(
            "viewer", target, Submission("request", "结束任务")
        ).item
        claim = core.claim_next(run, 1)
        end = ToolCall("finish", "finish", {"summary": "原始结算文本"})
        later = ToolCall("late", BIND_MEMBER.member, {"ref": asdict(INFO)})
        model = Model(
            (end,) if withdraw else (end, later),
            {"finish", "bind_member"},
            {"finish": {"error": "ABILITY_DENIED"}} if withdraw else None,
            {"bind_member"},
            during=(lambda: core.abilities.revoke(agent, END_TASK)) if withdraw else None,
        )
        result = await core.run_claim(claim, model, TurnSignal())
        assert result.reply.text == ("已结算" if withdraw else "原始结算文本")
        assert model.steps == (2 if withdraw else 1)
        assert all(
            binding["name"] != "branch_info"
            for binding in core.abilities.binding_snapshot(agent)["bindings"]
        )
        assert core.claim_next(run, 1) is None
    with open_core(database) as core, closing(sqlite3.connect(database)) as db:
        assert core.messages.delivery(agent, pending.delivery.delivery_id) == result
        if not withdraw:
            rows = db.execute(
                "SELECT call_id, state, result FROM managed_tool_calls "
                "WHERE turn_id = ? ORDER BY position",
                (result.turn_id,),
            ).fetchall()
            assert [(call, state) for call, state, _ in rows] == [
                ("finish", "returned"),
                ("late", "pending"),
            ]
            assert json.loads(rows[0][2]) == {"response": "原始结算文本"}
            core.messages.accept_external("viewer", target, Submission("next", "继续"))
            next_run = core.agents.attach_run(agent, "next")
            inputs, _ = core.messages.history_inputs(core.claim_next(next_run, 1))
            assert inputs == (
                Message("user", "结束任务"),
                end,
                ToolResult("finish", {"response": "原始结算文本"}),
                Message("assistant", "原始结算文本"),
            )
        assert db.execute(
            "SELECT count(*) FROM messages WHERE sender_turn_id = ?", (result.turn_id,)
        ).fetchone() == (1,)
