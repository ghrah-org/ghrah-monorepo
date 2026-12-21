import asyncio
import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import (
    DESCRIBE_TOOL,
    DISCOVERY_ENTRIES,
    EXECUTE_TOOL,
    LOAD_SKILL,
    SEARCH_SKILLS,
    SEARCH_TOOLS,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import (
    BranchTarget,
    TurnControlCommand,
)
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from test_component_tools import DEFINITION, DIALOGUE, FIRST, REF, SOURCE, EchoHost

SKILL = ToolRef("ghrah.ability-builder", "0.1.1", "ability-package-development-guide")
SECOND_REF = replace(REF, version="0.2.0")


def _declare(core, host, *, online=True):
    registry = core.abilities.component_tools
    assert registry.register_definition(SOURCE, DEFINITION)
    raw = DEFINITION.replace(b"'0.1.0'", b"'0.2.0'")
    other = replace(
        SOURCE, version=SECOND_REF.version, digest=f"sha256:{hashlib.sha256(raw).hexdigest()}"
    )
    assert registry.register_definition(other, raw)
    if online:
        registry.admit(FIRST)
        registry.register(FIRST, SOURCE.contract, (REF,), host.execute)


def _reply(call_id, *calls):
    return MeteredReply(call_id, "test", "model", None, None, None, calls)


def _call(call_id, entry, **parameters):
    return ToolCall(call_id, entry.member, parameters)


def _execute(call_id, target, **arguments):
    return _call(call_id, EXECUTE_TOOL, ref=asdict(target), arguments=arguments)


async def test_managed_discovery_lists_exact_versions_and_executes_unbound_targets(tmp_path):
    database = tmp_path / "core.db"
    host = EchoHost()
    missing = replace(REF, version="0.3.0")
    with (
        open_core(database, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        _declare(core, host)
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (*DISCOVERY_ENTRIES, DIALOGUE, REF, SKILL):
            core.abilities.grant(agent, ref)
        with pytest.raises(CoreError, match="自动声明"):
            core.abilities.bind(agent, "dispatch_alias", EXECUTE_TOOL)
        session = core.contexts.create_branch(agent, "发现工具", "create")[0]["branch_id"]
        target = BranchTarget(agent, session)
        scope = agent, target.branch_id
        base = core.contexts.configuration(*scope)
        core.contexts.configure(
            *scope, base["head_node_id"], {**base["configuration"], "tool_mode": "override"}, "set"
        )
        run = core.agents.attach_run(agent, "worker")

        class Model:
            managed_tool_calls = supports_tool_calls = supports_conversation = True

            async def step_for_turn(self, inputs, tools, call_id):
                assert {tool.ref for tool in tools} == {*DISCOVERY_ENTRIES, REF}
                user = next(
                    item
                    for item in reversed(inputs)
                    if isinstance(item, Message) and item.role == "user"
                )
                if not any(isinstance(item, ToolResult) for item in inputs):
                    assert user is inputs[-1]
                    assert user.text.startswith("读取\n\n<system-reminder>\n<available_skills>")
                    assert "- name: ability-package-development-guide" in user.text
                    assert "ref:" not in user.text and "{" not in user.text
                    assert user.text.count("- name: ability-package-development-guide") == 1
                    assert "# Ability 包开发指南" not in user.text
                    assert "<bound_skills>" not in user.text and "<skill " not in user.text
                    return _reply(
                        call_id,
                        _call("page-one", SEARCH_TOOLS, query="echo", limit=1),
                        _call("skills", SEARCH_SKILLS, query="Ability"),
                        _call("missing", DESCRIBE_TOOL, ref=asdict(missing)),
                        _call("load", LOAD_SKILL, ref=asdict(SKILL)),
                    )
                assert isinstance(inputs[-1], ToolResult)
                assert user.text.startswith("读取\n\n<system-reminder>\n<available_skills>")
                assert user.text.count("- name: ability-package-development-guide") == 1
                assert "# Ability 包开发指南" not in user.text
                assert [item for item in inputs if isinstance(item, Message)] == [user]
                results = {
                    item.call_id: item.value for item in inputs if isinstance(item, ToolResult)
                }
                if "invoke" not in results:
                    page = results["page-one"]
                    [row] = page["items"]
                    assert row["ref"] == asdict(REF)
                    assert row["declarable"] and row["executor_registered"] and row["in_turn_scope"]
                    assert "input_schema" not in row
                    assert page["next_cursor"] is None
                    assert [item["ref"] for item in results["skills"]["items"]] == [asdict(SKILL)]
                    assert results["missing"] == {"error": "ABILITY_DENIED"}
                    assert "Ability" in results["load"]["content"]
                    return _reply(
                        call_id,
                        _call(
                            "page-two",
                            SEARCH_TOOLS,
                            query="echo",
                            limit=1,
                            cursor=asdict(REF),
                        ),
                        _call("describe", DESCRIBE_TOOL, ref=asdict(REF)),
                        _execute("invoke", REF, value="真实目标"),
                        _execute("offline", SECOND_REF, value="离线目标"),
                    )
                assert results["page-two"]["items"] == []
                assert results["page-two"]["next_cursor"] is None
                assert results["describe"]["input_schema"]["required"] == ["value"]
                assert results["describe"]["executor_registered"]
                assert results["invoke"] == {"value": "真实目标"}
                assert results["offline"] == {"error": "ABILITY_DENIED"}
                return "发现与转调完成"

        turn = core.messages.accept_external("viewer", target, Submission("request", "读取")).turn
        claim = core.claim_next(run, 1)
        assert claim.turn.turn_id == turn.turn_id and claim.turn.delivery.exclusive
        finished = await core.run_claim(claim, Model(), TurnSignal())
        assert finished.reply is not None, finished.delivery.error
        assert finished.reply.text == "发现与转调完成"
        assert len(host.calls) == 1 and host.calls[0][0] == REF
        assert core.abilities.bindings(agent, REF)
        with closing(sqlite3.connect(database)) as db:
            outer, target_ref = db.execute(
                "SELECT tool_ref, target_ref FROM managed_tool_calls WHERE call_id = 'invoke'"
            ).fetchone()
        assert ToolRef(*json.loads(outer)) == EXECUTE_TOOL
        assert ToolRef(*json.loads(target_ref)) == REF


@pytest.mark.parametrize("withdraw", [None, "entry", "target"])
async def test_managed_dispatch_checks_scope_and_both_live_grants(tmp_path, withdraw):
    host = EchoHost()
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        _declare(core, host)
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (DIALOGUE, EXECUTE_TOOL, REF):
            core.abilities.grant(agent, ref)
        session = core.contexts.create_branch(agent, "工具范围", "create")[0]["branch_id"]
        target = BranchTarget(agent, session)
        run = core.agents.attach_run(agent, "worker")
        core.messages.accept_external("viewer", target, Submission("request", "读取"))
        claim = core.claim_next(run, 1)
        if withdraw:
            core.abilities.revoke(agent, EXECUTE_TOOL if withdraw == "entry" else REF)

        class Model:
            managed_tool_calls = supports_tool_calls = supports_conversation = True

            async def step_for_turn(self, inputs, _tools, call_id):
                if isinstance(inputs[-1], Message):
                    return _reply(
                        call_id,
                        _execute("current", REF, value="authorized"),
                        _execute("new", SECOND_REF, value="outside"),
                        _execute("recursive", EXECUTE_TOOL, value="outside"),
                        *(() if withdraw else (_execute("invalid", REF),)),
                    )
                results = {
                    item.call_id: item.value for item in inputs if isinstance(item, ToolResult)
                }
                denied = {"error": "ABILITY_DENIED"}
                assert results["new"] == results["recursive"] == denied
                assert results["current"] == (denied if withdraw else {"value": "authorized"})
                if not withdraw:
                    assert results["invalid"] == {"error": "INVALID_TOOL_ARGUMENTS"}
                return "范围已核对"

        if withdraw == "entry":
            result = await core.run_claim(claim, Model(), TurnSignal())
            assert result.reply.text == "范围已核对"
            assert host.calls == []
            return
        assert (await core.run_claim(claim, Model(), TurnSignal())).reply.text == "范围已核对"
        assert len(host.calls) == (0 if withdraw else 1)


async def test_managed_dispatch_never_replays_an_interrupted_call(tmp_path):
    database = tmp_path / "core.db"
    host, signal = EchoHost(), TurnSignal()
    host.block = True

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, _tools, call_id):
            if isinstance(inputs[-1], Message):
                return _reply(call_id, _execute("interrupted", REF, value="once"))
            assert inputs[-1] == ToolResult(
                "interrupted", {"error": "TOOL_INTERRUPTED", "effect": "unknown"}
            )
            return "已记录未知效果"

    with (
        open_core(database, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        _declare(core, host)
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (EXECUTE_TOOL, DIALOGUE, REF):
            core.abilities.grant(agent, ref)
        session = core.contexts.create_branch(agent, "暂停测试", "create")[0]["branch_id"]
        target = BranchTarget(agent, session)
        run = core.agents.attach_run(agent, "worker")
        turn = core.messages.accept_external("viewer", target, Submission("request", "调用")).turn
        claim = core.claim_next(run, 1)
        running = asyncio.create_task(core.run_claim(claim, Model(), signal))
        await asyncio.wait_for(host.entered.wait(), 2)
        command = TurnControlCommand(
            target.branch_id, turn.turn_id, turn.delivery.delivery_id, 1, "pause", run.instance_id
        )
        core.messages.controls.request(agent, command, "hard")
        signal.hard_pause()
        assert (await running).delivery.state == "paused"

    reopened_host = EchoHost()
    with open_core(database) as core, closing(AbilityLibrary(core, None, core_tools)):
        _declare(core, reopened_host)
        run = core.agents.attach_run(agent, "next-worker")
        core.messages.controls.request(
            agent, replace(command, instance_id=None, request_id="resume"), "resume"
        )
        claim = core.claim_next(run, 1)
        reply = await core.run_claim(claim, Model(), TurnSignal())
        assert reply.reply.text == "已记录未知效果"
        assert reopened_host.calls == []
