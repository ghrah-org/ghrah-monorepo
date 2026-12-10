import asyncio
import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.builtin.fs_tools import FilesystemScope, FilesystemTools, WorkspaceFileScope
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.model_usage import MeteredReply
from ghrah.agents.turn_executor import TurnSignal
from ghrah.agents.turn_state import ToolCall, ToolResult
from ghrah.chat.actor import Message
from ghrah.communication.records import RoomAddress, TurnControlCommand
from ghrah.communication.submission import Submission
from ghrah.core import open_core

_READ = ToolRef("ghrah.core", "0.1.0", "session_info")
_DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")
_WORKSPACE_READ = ToolRef("ghrah.fs", "0.1.0", "read_file")


@pytest.mark.parametrize("mounted", [False, True])
async def test_core_declares_the_same_branch_tool_with_or_without_workspace(tmp_path, mounted):
    (tmp_path / "note.txt").write_text("对照", encoding="utf-8")

    async def scope(_run):
        return WorkspaceFileScope(tmp_path, (tmp_path,), (), 1)

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, tools, call_id):
            assert [tool.name for tool in tools] == ["read_file"]
            if isinstance(inputs[-1], Message):
                return MeteredReply(
                    call_id,
                    "endpoint",
                    "model",
                    None,
                    None,
                    None,
                    (ToolCall("read-note", "read_file", {"file_path": "note.txt"}),),
                )
            assert isinstance(inputs[-1], ToolResult)
            assert inputs[-1].call_id == "read-note"
            if mounted:
                assert inputs[-1].value["content"] == "对照"
            else:
                assert inputs[-1].value == {"error": "TOOL_UNAVAILABLE"}
            return "已收到回执"

    filesystem = FilesystemTools({}, workspace=scope, workspace_active=lambda _: True)
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools, filesystem=filesystem if mounted else None)),
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (_DIALOGUE, _WORKSPACE_READ):
            core.abilities.grant(agent, ref)
        core.abilities.bind(agent, "read_file", _WORKSPACE_READ)
        context, _ = core.contexts.create(agent, "工具对照", "create")
        target = core.messages.default_target(agent, context["session_id"])
        snapshot = core.contexts.configuration(agent, context["session_id"], target.branch_id)
        assert snapshot["tools"] == [
            {
                "name": "read_file",
                "ref": asdict(_WORKSPACE_READ),
                "declared": True,
                "reason": None,
                "executor_registered": mounted,
            }
        ]
        run = core.agents.attach_run(agent, "instance")
        core.messages.accept_external("viewer", target, Submission("read", "读取"))
        claim = core.claim_next(run, 1)
        turn = await core.run_claim(claim, Model(), TurnSignal())
        assert turn.reply.text == "已收到回执"


@pytest.mark.parametrize("active", [False, True], ids=["no-workspace", "rebind"])
async def test_managed_workspace_requires_runtime_scope_and_current_binding(tmp_path, active):
    (tmp_path / "note.txt").write_text("未获当前调用授权的文件", encoding="utf-8")
    reading, release = asyncio.Event(), asyncio.Event()

    async def scope(_run):
        assert active
        reading.set()
        await release.wait()
        return WorkspaceFileScope(tmp_path, (tmp_path,), (), 1)

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, tools, call_id):
            if isinstance(inputs[-1], Message):
                assert [tool.name for tool in tools] == ["read_file"]
                return MeteredReply(
                    call_id,
                    "endpoint",
                    "model",
                    None,
                    None,
                    None,
                    (ToolCall("workspace-read", "read_file", {"file_path": "note.txt"}),),
                )
            assert inputs[-1] == ToolResult(
                "workspace-read", {"error": "ABILITY_DENIED" if active else "ACCESS_DENIED"}
            )
            return "本次读取已拒绝"

    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("Agent", "worker").agent_id
        filesystem = FilesystemTools(
            {agent: FilesystemScope(tmp_path)}, workspace=scope, workspace_active=lambda _: active
        )
        with closing(AbilityLibrary(core, None, core_tools, filesystem=filesystem)):
            session, _ = core.contexts.create(agent, "测试上下文", "context")
            session_id = session["session_id"]
            core.abilities.grant(agent, _DIALOGUE)
            core.abilities.grant(agent, _WORKSPACE_READ)
            binding = core.abilities.bind(agent, "read_file", _WORKSPACE_READ)
            target = core.messages.default_target(agent, session_id)
            snapshot = core.contexts.configuration(agent, session_id, target.branch_id)
            ref = asdict(_WORKSPACE_READ)
            core.contexts.configure(
                agent,
                session_id,
                target.branch_id,
                snapshot["head_node_id"],
                {
                    **snapshot["configuration"],
                    "abilities": [ref],
                    "bindings": [{"name": "read_file", "ref": ref}],
                },
                "configure",
            )
            run = core.agents.attach_run(agent, "instance")
            core.messages.accept_external(
                "viewer",
                core.messages.default_target(agent, session_id),
                Submission("request", "查"),
            )
            claim = core.claim_next(run, 1)
            async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
                execution = tasks.create_task(core.run_claim(claim, Model(), TurnSignal()))
                if active:
                    await reading.wait()
                    core.abilities.unbind(agent, "read_file")
                    replacement = core.abilities.bind(agent, "read_file", _WORKSPACE_READ)
                    assert replacement.binding_id != binding.binding_id
                    release.set()
                assert (await execution).reply.text == "本次读取已拒绝"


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
        assert core.active_session(run) == session_id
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
        session, _ = core.contexts.create(agent, "测试上下文", "context")
        session_id = session["session_id"]
        core.abilities.grant(agent, _DIALOGUE)
        core.abilities.grant(agent, _READ)
        core.abilities.bind(agent, "read", _READ)
        address = core.messages.default_target(agent, session_id)
        snapshot = core.contexts.configuration(agent, session_id, address.branch_id)
        ref = asdict(_READ)
        core.contexts.configure(
            agent,
            session_id,
            address.branch_id,
            snapshot["head_node_id"],
            {
                **snapshot["configuration"],
                "abilities": [ref],
                "bindings": [{"name": "read", "ref": ref}],
            },
            "configure",
        )
        run = core.agents.attach_run(agent, "instance")
        room = RoomAddress("project", "room")
        core.messages.accept_external_many(
            "viewer",
            (core.messages.default_target(agent, session_id),),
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
