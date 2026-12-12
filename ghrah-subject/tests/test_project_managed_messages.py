import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from aiohttp import web
from ghrah_kernel.integration.identity import Subject
from ghrah_subject.agent_messages import AgentMessages
from ghrah_subject.storage import SubjectError
from project_execution_fixture import model_edition
from test_project_execution import (
    CONVERSATION,
    _create_agent,
    _edition,
    _wait_delivery,
    _wait_state,
)
from test_project_managed_tools import _reply

_AGENT = "project/project-agent-"
_EFFECT = {"package": "ghrah.project_message", "version": "0.2.0", "member": "send"}


async def test_managed_message_uses_original_branch_and_survives_pause_restart(tmp_path):
    targets = {}
    receipts = {}
    paused_at_model = asyncio.Event()
    provider_cancelled = asyncio.Event()

    async def infer(request):
        messages = (await request.json())["messages"]
        user = [item["content"] for item in messages if item["role"] == "user"][-1]
        if messages[-1]["role"] != "tool":
            target, branch = targets[user]
            arguments = {"target_agent_id": target, "branch_id": branch, "text": f"发送{user}"}
            return _reply(
                calls=[
                    {
                        "id": "send-call",
                        "type": "function",
                        "function": {"name": "send", "arguments": json.dumps(arguments)},
                    }
                ]
            )
        result = json.loads(messages[-1]["content"])
        if user == "定向发信":
            if user not in receipts:
                receipts[user] = result
                paused_at_model.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    provider_cancelled.set()
            assert result == receipts[user]
        else:
            assert "error" in result
            receipts[user] = result
        return _reply(text="已确认")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        workspace = tmp_path / "work"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            sender, ((room, session), _) = await _create_agent(call, workspace)
            creator = await call(_AGENT + "get", sender)

            async def target(project, request):
                made = await call(
                    _AGENT + "create",
                    {
                        "project_id": project,
                        "name": request,
                        "request_id": request,
                        "template_id": creator["template_id"],
                        "template_revision": 1,
                        "abilities": [CONVERSATION],
                    },
                )
                identity = {"project_id": project, "agent_id": made["agent_id"]}
                branch = await call(
                    _AGENT + "branch-create",
                    {**identity, "name": "独立收件分支", "request_id": "branch-" + request},
                )
                assert "session_id" not in branch
                return made["agent_id"], branch["branch_id"]

            targets["定向发信"] = await target(sender["project_id"], "recipient")
            foreign = await call(
                "project/project-create", {"name": "外部项目", "request_id": "foreign"}
            )
            targets["跨项目"] = await target(foreign["project_id"], "foreign-recipient")
            await call(_AGENT + "ability-grant", {**sender, "ref": _EFFECT})
            await call(_AGENT + "ability-bind", {**sender, "ref": _EFFECT, "name": "send"})
            scope = {**sender, "room_id": room.room_id, "branch_id": session.branch_id}
            (main,) = (await call(_AGENT + "chain-branches", scope))["items"]
            fork = await call(
                _AGENT + "chain-fork",
                {
                    **scope,
                    "branch_id": main["branch_id"],
                    "node_id": main["head_node_id"],
                    "name": "指定来源",
                    "request_id": "fork",
                },
            )
            scope["branch_id"] = fork["branch_id"]
            configuration = await call(_AGENT + "branch-configuration", scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "expected_head": configuration["head_node_id"],
                    "request_id": "send-tool",
                    "configuration": {
                        **configuration["configuration"],
                        "abilities": [_EFFECT],
                        "tool_mode": "override",
                        "bindings": [{"name": "send", "ref": _EFFECT}],
                    },
                },
            )
            await call(_AGENT + "start", sender)

            async def submit(call, prompt, key):
                response = await call(
                    "/api/project-room/messages",
                    {
                        **sender,
                        "room_id": room.room_id,
                        "branch_id": fork["branch_id"],
                        "text": prompt,
                        "client_request_id": key,
                    },
                )
                return await _wait_delivery(database, response["deliveries"][0]["delivery_id"])

            source_turn = await submit(call, "定向发信", "success")
            await asyncio.wait_for(paused_at_model.wait(), 8)
            transcript = await call(
                "/api/project-room/transcript",
                {"project_id": sender["project_id"], "room_id": room.room_id},
            )
            original = next(row for row in transcript["turns"] if row["turn_id"] == source_turn)
            control = {
                **scope,
                **{
                    key: original[key]
                    for key in ("turn_id", "delivery_id", "generation", "instance_id")
                },
            }
            assert set(receipts["定向发信"]) == {
                "message_id",
                "delivery_id",
                "agent_id",
                "branch_id",
                "sequence",
            }
            assert isinstance(receipts["定向发信"]["sequence"], str)
            await call(_AGENT + "turn-pause", {**control, "mode": "hard", "request_id": "pause"})
            await asyncio.wait_for(provider_cancelled.wait(), 5)
            await _wait_state(database, source_turn, "paused")

        async with _edition(manifest, {}) as call:
            if (await call(_AGENT + "get", sender))["runtime"]["phase"] == "disabled":
                await call(_AGENT + "start", sender)
            await call(_AGENT + "turn-resume", {**control, "request_id": "resume"})
            await _wait_state(database, source_turn, "completed")
            external = await submit(call, "跨项目", "external")
            await _wait_state(database, external, "completed")
            assert receipts["跨项目"] == {"error": "NOT_FOUND"}
            with closing(sqlite3.connect(database)) as db:
                assert db.execute(
                    """SELECT m.message_id, m.sender_id, m.sender_branch_id,
                              m.sender_turn_id, d.agent_id, d.branch_id, d.state
                       FROM messages m JOIN deliveries d USING(message_id)
                       WHERE m.sender_turn_id IS NOT NULL AND m.kind = 'request'"""
                ).fetchall() == [
                    (
                        receipts["定向发信"]["message_id"],
                        sender["agent_id"],
                        fork["branch_id"],
                        source_turn,
                        *targets["定向发信"],
                        "pending",
                    ),
                ]
                assert db.execute(
                    """SELECT e.turn_id, e.model_step, e.position, e.message_id,
                              c.execution_generation
                       FROM managed_message_effects e JOIN managed_tool_calls c
                         USING (turn_id, model_step, position)"""
                ).fetchall() == [(source_turn, 1, 0, receipts["定向发信"]["message_id"], 1)]
    finally:
        await runner.cleanup()


async def test_internal_managed_send_rejects_noncore_even_with_well_formed_payload():
    manager = AgentMessages(None, None, None, None)
    for caller in ("observer", "project-agent-runtime"):
        context = SimpleNamespace(principal=Subject("ghrah", caller, "service").ref)
        with pytest.raises(SubjectError) as exception:
            await manager.send_managed(
                context,
                address={
                    "agent_id": "b" * 32,
                    "instance_id": "c" * 32,
                    "branch_id": "d" * 32,
                    "room_id": None,
                },
                arguments={"target_agent_id": "e" * 32, "branch_id": "f" * 32, "text": "内容"},
            )
        assert exception.value.code == "ACCESS_DENIED"
