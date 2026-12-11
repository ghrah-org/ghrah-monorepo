import asyncio
from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.turn_executor import TurnSignal
from ghrah.communication.records import TurnControlCommand
from ghrah_core import open_core
from ghrah_core.ability_records import AbilityPackage, GrantDecision, ToolRef, ToolSpec
from ghrah_core.actor import Message
from ghrah_core.agent_directory import AgentTemplate
from ghrah_core.errors import CoreError
from ghrah_core.message_records import DeliveryState
from ghrah_core.messages import Submission
from ghrah_core.turn_executor import ToolCall, ToolResult

ECHO = ToolRef("examples", "1.0.0", "echo")
SEND = ToolRef("examples", "1.0.0", "send_to_peer")
PACKAGE = AbilityPackage(
    "examples", "1.0.0", (ToolSpec("echo", "返回短文本"), ToolSpec("send_to_peer", "定向发送"))
)


def test_installed_versions_and_admin_permissions_survive_template_reconciliation(tmp_path):
    async def send(run, arguments):
        return None

    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("甲", "worker")
        assert core.abilities.catalog.install(PACKAGE)
        assert not core.abilities.catalog.install(PACKAGE)
        with pytest.raises(CoreError, match="已有不同定义"):
            core.abilities.catalog.install(
                AbilityPackage("examples", "1.0.0", (ToolSpec("echo", "改写"),))
            )
        assert core.abilities.catalog.install(
            AbilityPackage("examples", "2.0.0", (ToolSpec("echo", ""),))
        )
        assert core.abilities.explain(agent.agent_id, ECHO) == GrantDecision(False, None)
        with pytest.raises(CoreError, match="尚未获授"):
            core.abilities.bind(agent.agent_id, "echo", ECHO)
        core.abilities.apply_template_grants(agent.agent_id, [ECHO])
        old_binding = core.abilities.bind(agent.agent_id, "echo", ECHO)
        assert core.abilities.explain(agent.agent_id, ECHO) == GrantDecision(True, "template")
        core.abilities.grant(agent.agent_id, SEND)
        core.abilities.bind(agent.agent_id, "send", SEND)
        core.abilities.revoke(agent.agent_id, ECHO)
    with open_core(database, tools={SEND: send}) as core:
        run = core.agents.attach_run(agent.agent_id, "new-run")
        core.abilities.apply_template_grants(agent.agent_id, [ECHO])
        assert [item.version for item in core.abilities.catalog.list()] == ["1.0.0", "2.0.0"]
        assert core.abilities.explain(agent.agent_id, ECHO) == GrantDecision(False, "admin")
        assert core.abilities.explain(agent.agent_id, SEND) == GrantDecision(True, "admin")
        assert [bound.ref for bound in core.abilities.tools(run)] == [SEND]
        core.abilities.grant(agent.agent_id, ECHO)
        new_binding = core.abilities.bind(agent.agent_id, "echo", ECHO)
        assert new_binding.binding_id != old_binding.binding_id
        assert [bound.ref for bound in core.abilities.tools(run)] == [SEND]


async def test_model_tool_results_drive_a_directed_exchange_between_two_agents(tmp_path):
    async def echo(run, arguments):
        assert run == run_a
        return {"text": arguments["text"].upper()}

    async def send_to_peer(run, arguments):
        assert run == run_a
        receipt = core.messages.send_from(
            claim_a,
            (core.messages.default_target(b.agent_id, session_b.session_id),),
            Submission("from-a", arguments["text"]),
        )
        return {"accepted": receipt.turns[0].message.message_id}

    class SenderModel:
        supports_conversation = True

        async def step(self, inputs, tools):
            assert {tool.name for tool in tools} == {"echo", "send"}
            if isinstance(inputs[-1], Message):
                return ToolCall("echo-call", "echo", {"text": inputs[-1].text})
            if inputs[-1].call_id == "echo-call":
                assert inputs[-1] == ToolResult("echo-call", {"text": "PING"})
                return ToolCall("send-call", "send", {"text": inputs[-1].value["text"]})
            assert isinstance(inputs[-1], ToolResult) and "accepted" in inputs[-1].value
            return "已转交给乙"

    class RecipientModel:
        supports_conversation = True

        async def step(self, inputs, tools):
            assert not tools and inputs[-1] == Message("user", "PING")
            return "PONG"

    with (
        open_core(
            tmp_path / "core.sqlite3",
            templates=(AgentTemplate("worker"),),
            tools={ECHO: echo, SEND: send_to_peer},
        ) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        a = core.agents.create("甲", "worker")
        b = core.agents.create("乙", "worker")
        (session_a,) = core.agents.sessions(a.agent_id)
        (session_b,) = core.agents.sessions(b.agent_id)
        run_a = core.agents.attach_run(a.agent_id, "run-a")
        run_b = core.agents.attach_run(b.agent_id, "run-b")
        core.abilities.catalog.install(PACKAGE)
        conversation = ToolRef("ghrah.core", "0.1.0", "conversation")
        core.abilities.grant(a.agent_id, conversation)
        core.abilities.grant(b.agent_id, conversation)
        core.abilities.grant(a.agent_id, ECHO)
        core.abilities.grant(a.agent_id, SEND)
        echo_bound = core.abilities.bind(a.agent_id, "echo", ECHO)
        core.abilities.bind(a.agent_id, "send", SEND)
        with pytest.raises(CoreError, match="工具绑定已失效"):
            await core.abilities.execute(run_b, echo_bound, {"text": "无权限"})

        core.messages.accept_external(
            "room",
            core.messages.default_target(a.agent_id, session_a.session_id),
            Submission("first", "ping"),
        )
        claim_a = core.messages.claim(run_a)
        turn_a = await core.run_claim(claim_a, SenderModel(), TurnSignal())
        assert turn_a.reply.text == "已转交给乙"
        turn_b = await core.run_next(run_b, RecipientModel())
        assert turn_b.reply.text == "PONG"
        assert turn_b.reply.reply_to == turn_b.message.message_id
        assert core.messages.sent(a.agent_id, session_a.session_id) == (turn_b,)


async def test_revocation_while_model_is_awaiting_prevents_effect(tmp_path):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def echo(run, arguments):
        calls.append(arguments)
        return None

    class Model:
        async def step(self, inputs, tools):
            assert tools[0].name == "echo"
            entered.set()
            await release.wait()
            return ToolCall("late", "echo", {"text": "迟到"})

    with open_core(
        tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),), tools={ECHO: echo}
    ) as core:
        agent = core.agents.create("甲", "worker")
        (session,) = core.agents.sessions(agent.agent_id)
        run = core.agents.attach_run(agent.agent_id, "run")
        core.abilities.catalog.install(PACKAGE)
        core.abilities.grant(agent.agent_id, ECHO)
        stale_tool = core.abilities.bind(agent.agent_id, "echo", ECHO)
        core.messages.accept_external(
            "room",
            core.messages.default_target(agent.agent_id, session.session_id),
            Submission("first", "调用工具"),
        )
        async with asyncio.TaskGroup() as tasks:
            execution = tasks.create_task(core.run_next(run, Model()))
            async with asyncio.timeout(3):
                await entered.wait()
            core.abilities.revoke(agent.agent_id, ECHO)
            core.abilities.grant(agent.agent_id, ECHO)
            core.abilities.bind(agent.agent_id, "echo", ECHO)
            release.set()
        assert execution.result().delivery.state == DeliveryState.FAILED
        assert execution.result().delivery.error == "ABILITY_DENIED"
        assert calls == []
        with pytest.raises(CoreError, match="工具绑定已失效"):
            await core.abilities.execute(run, stale_tool, {})


async def test_hard_pause_preserves_unconfirmed_tool_result_without_replaying_effect(tmp_path):
    entered = asyncio.Event()
    calls = 0

    async def echo(_run, _arguments):
        nonlocal calls
        calls += 1
        entered.set()
        await asyncio.Event().wait()

    class Model:
        supports_conversation = True

        async def step(self, inputs, tools):
            if isinstance(inputs[-1], Message):
                return ToolCall("effect", "echo", {})
            assert inputs[-2] == ToolCall("effect", "echo", {})
            assert inputs[-1] == ToolResult(
                "effect", {"error": "TOOL_INTERRUPTED", "effect": "unknown"}
            )
            return "已根据中断结果继续"

    with (
        open_core(
            tmp_path / "core.db", templates=(AgentTemplate("worker"),), tools={ECHO: echo}
        ) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("工具测试", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        core.abilities.catalog.install(PACKAGE)
        core.abilities.grant(agent, ECHO)
        core.abilities.grant(agent, ToolRef("ghrah.core", "0.1.0", "conversation"))
        core.abilities.bind(agent, "echo", ECHO)
        run = core.agents.attach_run(agent, "instance")
        core.messages.accept_external(
            "viewer",
            core.messages.default_target(agent, session.session_id),
            Submission("test", "工具"),
        )
        claim = core.messages.claim(run, slots=2)
        assert claim.turn.delivery.exclusive
        turn = claim.turn
        args = (turn.delivery.branch_id, turn.turn_id, turn.delivery.delivery_id, 1)
        signal = TurnSignal()
        async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
            executing = tasks.create_task(core.run_claim(claim, Model(), signal))
            await entered.wait()
            core.messages.controls.request(
                agent, TurnControlCommand(*args, "pause", run.instance_id), "hard"
            )
            signal.hard_pause()
            paused = await executing
            assert paused.delivery.state == "paused"
        core.messages.controls.request(agent, TurnControlCommand(*args, "resume"), "resume")
        resumed = core.messages.claim(run, slots=2)
        assert resumed.turn.delivery.exclusive
        assert (
            await core.run_claim(resumed, Model(), TurnSignal())
        ).reply.text == "已根据中断结果继续"
        assert calls == 1
