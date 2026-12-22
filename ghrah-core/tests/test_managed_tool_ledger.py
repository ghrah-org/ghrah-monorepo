import asyncio
import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.legacy.ability.records import (
    AbilityPackage,
    ToolRef,
    ToolSpec,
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
    RoomAddress,
    TurnControlCommand,
)
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core

_READ = ToolRef("ghrah.core", "0.1.0", "branch_info")
_DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")


@pytest.mark.parametrize("pause, abort", [("soft", False), ("hard", False), ("hard", True)])
async def test_managed_batch_is_exclusive_on_resume_and_does_not_reissue_started_calls(
    tmp_path, pause, abort
):
    entered = asyncio.Event()
    allow_model_reply = asyncio.Event()
    invoked = []

    async def read(run, arguments):
        invoked.append(arguments["request"])
        if arguments["request"] == "first":
            entered.set()
            await asyncio.Event().wait()
        assert core.active_branch(run) == address.branch_id
        return {"number": arguments["request"]}

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, tools, call_id):
            if isinstance(inputs[-1], Message):
                assert [item.name for item in tools] == ["read"]
                if pause == "soft":
                    entered.set()
                    await allow_model_reply.wait()
                return MeteredReply(
                    call_id,
                    "endpoint",
                    "model",
                    None,
                    None,
                    None,
                    (
                        ToolCall("first", "read", {"request": "first"}),
                        ToolCall("second", "read", {"request": "second"}),
                    ),
                )
            expected = (
                [{"error": "ABILITY_DENIED"}] * 2
                if pause == "soft"
                else [
                    {"error": "TOOL_INTERRUPTED", "effect": "unknown"},
                    {"number": "second"},
                ]
            )
            assert inputs[-2:] == tuple(
                ToolResult(call_id, value)
                for call_id, value in zip(("first", "second"), expected, strict=True)
            )
            return "完成"

    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        core.abilities.catalog.install(
            AbilityPackage(
                _READ.package,
                _READ.version,
                (
                    ToolSpec(_READ.member, "读取", {"type": "object"}),
                    ToolSpec(_DIALOGUE.member, "对话"),
                ),
            )
        )
        core.abilities.replace_package_members(
            {_READ: read}, (), conversations=(_DIALOGUE,), readonly=(_READ,)
        )
        agent = core.agents.create("Agent", "worker").agent_id
        session, _ = core.contexts.create_branch(agent, "测试上下文", "context")
        branch_id = session["branch_id"]
        core.abilities.grant(agent, _DIALOGUE)
        core.abilities.grant(agent, _READ)
        core.abilities.bind(agent, "read", _READ)
        address = BranchTarget(agent, branch_id)
        snapshot = core.contexts.configuration(agent, address.branch_id)
        ref = asdict(_READ)
        core.contexts.configure(
            agent,
            address.branch_id,
            snapshot["head_node_id"],
            {
                **snapshot["configuration"],
                "abilities": [ref],
                "tool_mode": "override",
                "bindings": [{"name": "read", "ref": ref}],
            },
            "configure",
        )
        run = core.agents.attach_run(agent, "instance")
        room = RoomAddress("project", "room")
        core.messages.accept_external_many(
            "viewer",
            (BranchTarget(agent, branch_id),),
            Submission("request", "查"),
            room=room,
        )
        claim = core.claim_next(run, 2)
        signal = TurnSignal()
        turn_id = claim.turn.turn_id
        args = (address.branch_id, claim.turn.turn_id, claim.turn.delivery.delivery_id, 1)

        def states():
            calls = core.messages.room_tool_statuses(room, (turn_id,)).get(turn_id, [])
            return [(call["call_id"], call["state"], call["error"]) for call in calls]

        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            execution = tasks.create_task(core.run_claim(claim, Model(), signal))
            await entered.wait()
            if pause == "hard":
                assert states() == [("first", "running", None), ("second", "queued", None)]
                assert (
                    core.messages.room_tool_statuses(RoomAddress("project", "other"), (turn_id,))
                    == {}
                )
            core.messages.controls.request(
                agent,
                TurnControlCommand(*args, "pause", run.instance_id),
                pause,
            )
            if pause == "soft":
                allow_model_reply.set()
            else:
                signal.hard_pause()
            assert (await execution).delivery.state == "paused"

        if pause == "hard":
            assert states() == [
                ("first", "unknown", "TOOL_INTERRUPTED"),
                ("second", "queued", None),
            ]
        if abort:
            core.messages.controls.request(
                agent, TurnControlCommand(*args, "abort", run.instance_id), "abort"
            )
            assert states() == [
                ("first", "unknown", "TOOL_INTERRUPTED"),
                ("second", "skipped", None),
            ]
            return
        if pause == "soft":
            core.abilities.revoke(agent, _READ)
            assert not core.abilities.tools(run)
        core.messages.controls.request(agent, TurnControlCommand(*args, "resume"), "resume")
        resumed = core.claim_next(run, 2)
        assert resumed.turn.delivery.exclusive
        settled = await core.run_claim(resumed, Model(), TurnSignal())
        assert settled.reply.text == "完成"
        assert states() == (
            [(key, "failed", "ABILITY_DENIED") for key in ("first", "second")]
            if pause == "soft"
            else [("first", "unknown", "TOOL_INTERRUPTED"), ("second", "completed", None)]
        )
        assert invoked == ([] if pause == "soft" else ["first", "second"])
        with closing(sqlite3.connect(database)) as db:
            rows = db.execute(
                """SELECT call_id, execution_generation, error_code FROM managed_tool_calls
                   ORDER BY model_step, position"""
            ).fetchall()
        assert rows == (
            [("first", 2, "ABILITY_DENIED"), ("second", 2, "ABILITY_DENIED")]
            if pause == "soft"
            else [("first", 1, "TOOL_INTERRUPTED"), ("second", 2, None)]
        )
