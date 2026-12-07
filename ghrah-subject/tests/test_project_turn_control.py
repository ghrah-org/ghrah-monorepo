import asyncio
from collections import Counter

import pytest
from agentconf import AgentsConfig
from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_state

_AGENT = "project/project-agent-"
_SEND = "/api/project-room/messages"
_READ = "/api/project-room/transcript"


@pytest.mark.parametrize("slots", [1, 2])
async def test_project_turn_control_uses_branch_endpoint_and_resumes_after_restart(tmp_path, slots):
    first_a, cancelled_a, first_b, release_b = (asyncio.Event() for _ in range(4))
    endpoint_change_entered = asyncio.Event()
    requests = Counter()
    inputs = {}

    async def infer(request):
        payload = await request.json()
        messages = [row["content"] for row in payload["messages"]]
        text = messages[-1]
        requests[text] += 1
        inputs[text] = (request.path, payload["model"], messages)
        if text == "甲一" and requests[text] == 1:
            first_a.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled_a.set()
                raise
        elif text == "乙一":
            first_b.set()
            await release_b.wait()
        elif text == "检查原端点":
            endpoint_change_entered.set()
            await asyncio.Event().wait()
        return web.json_response({"choices": [{"message": {"content": f"回复{text}"}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    app.router.add_post("/alternate/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1], slots=slots)
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"

        async def transcript(call, room):
            return (await call(_READ, {"project_id": room.project_id, "room_id": room.room_id}))[
                "turns"
            ]

        async def read_turn(call, room, turn_id):
            return next(item for item in await transcript(call, room) if item["turn_id"] == turn_id)

        def _target(turn, request_id):
            return {
                **agent,
                **{
                    key: turn[key]
                    for key in (
                        "session_id",
                        "turn_id",
                        "delivery_id",
                        "branch_id",
                        "generation",
                        "instance_id",
                    )
                },
                "request_id": request_id,
            }

        async with _edition(manifest, {}) as call:
            agent, ((room_a, _), (room_b, session_b)) = await _create_agent(call, workspace)
            scope_b = {**agent, "session_id": session_b.session_id}
            (main_b,) = (await call(_AGENT + "chain-branches", scope_b))["items"]
            branch_b = {**scope_b, "branch_id": main_b["branch_id"]}
            initial = await call(_AGENT + "branch-configuration", branch_b)
            await call(
                _AGENT + "branch-configure",
                {
                    **branch_b,
                    "expected_head": initial["head_node_id"],
                    "request_id": "configure-b",
                    "configuration": {
                        **initial["configuration"],
                        "system_prompt": "乙室独立提示",
                        "model_endpoint": "alternate",
                    },
                },
            )
            fork = await call(
                _AGENT + "chain-fork",
                {
                    **branch_b,
                    "node_id": main_b["head_node_id"],
                    "name": "乙室派生",
                    "request_id": "fork-third",
                },
            )
            await call(_AGENT + "start", agent)

            async def send(room, key, text, **extra):
                result = await call(
                    _SEND,
                    {
                        **agent,
                        "room_id": room.room_id,
                        "client_request_id": key,
                        "text": text,
                        **extra,
                    },
                )
                return result["deliveries"][0]["turn_id"]

            a = await send(room_a, "first-a", "甲一")
            await asyncio.wait_for(first_a.wait(), 5)
            a_next = await send(room_a, "second-a", "甲二")
            b = await send(room_b, "first-b", "乙一")
            if slots == 2:
                await asyncio.wait_for(first_b.wait(), 5)
            c = await send(room_b, "third-branch", "乙室派生消息", branch_id=fork["branch_id"])
            state = (await call(_AGENT + "get", agent))["runtime"]
            assert state["occupied_slots"] == slots
            assert {turn["turn_id"] for turn in state["active_turns"]} == (
                {a, b} if slots == 2 else {a}
            )
            assert state["turn_id"] == (a if slots == 1 else None)
            assert (await read_turn(call, room_b, c))["state"] == "pending"
            original = await read_turn(call, room_a, a)
            soft = await call(_AGENT + "turn-pause", {**_target(original, "soft"), "mode": "soft"})
            assert soft["state"] == "pausing" and soft["pause_mode"] == "soft"
            assert not cancelled_a.is_set()
            hard = await call(_AGENT + "turn-pause", {**_target(original, "hard"), "mode": "hard"})
            assert hard["state"] in ("pausing", "paused")
            await asyncio.wait_for(cancelled_a.wait(), 5)
            await _wait_state(database, a, "paused")
            await asyncio.wait_for(first_b.wait(), 5)
            assert (await read_turn(call, room_b, b))["state"] == "processing"
            release_b.set()
            await _wait_state(database, b, "completed")
            await _wait_state(database, c, "completed")
            assert (await read_turn(call, room_a, a_next))["state"] == "pending"
            paused = await read_turn(call, room_a, a)

        async with _edition(manifest, {}) as call:
            assert (await read_turn(call, room_a, a))["state"] == "paused"
            if (await call(_AGENT + "get", agent))["runtime"]["phase"] == "disabled":
                await call(_AGENT + "start", agent)
            resume = _target(paused, "resume")
            resumed = await call(_AGENT + "turn-resume", resume)
            assert resumed["state"] == "resume_queued"
            await _wait_state(database, a, "completed")
            assert not (await call(_AGENT + "turn-resume", resume))["changed"]
            await _wait_state(database, a_next, "completed")
            end = await read_turn(call, room_a, a)
            assert (end["turn_id"], end["delivery_id"], end["generation"]) == (
                a,
                original["delivery_id"],
                2,
            )
            assert end["reply"]["text"] == "回复甲一"
            await call(
                _AGENT + "turn-abort", _target(original, "stale"), expected_error="STALE_DELIVERY"
            )
            if slots == 2:
                drift = await send(room_b, "endpoint-drift", "检查原端点")
                await asyncio.wait_for(endpoint_change_entered.wait(), 5)
                running = await read_turn(call, room_b, drift)
                await call(
                    _AGENT + "turn-pause", {**_target(running, "drift-pause"), "mode": "hard"}
                )
                await _wait_state(database, drift, "paused")
                with AgentsConfig(tmp_path / "agentconf.db") as config:
                    endpoint = config.resolve_model_endpoint("alternate")
                    config.delete_model_endpoint("alternate", expected_revision=endpoint.revision)
                await call(_AGENT + "turn-resume", _target(running, "drift-resume"))
                await _wait_state(database, drift, "paused")
                blocked = await read_turn(call, room_b, drift)
                assert blocked["error"] == "MODEL_CONFIGURATION_UNAVAILABLE"
                assert blocked["generation"] == 2 and requests["检查原端点"] == 1
                aborted = await call(_AGENT + "turn-abort", _target(blocked, "drift-abort"))
                assert aborted["state"] == "interrupted" and aborted["error"] == "TURN_ABORTED"
        assert requests["甲一"] == 2
        assert inputs["甲一"] == ("/v1/chat/completions", "test-model", ["采用项目模型", "甲一"])
        assert inputs["乙一"] == (
            "/alternate/v1/chat/completions",
            "alternate-model",
            ["乙室独立提示", "乙一"],
        )
        assert inputs["甲二"][-1] == ["采用项目模型", "甲一", "回复甲一", "甲二"]
    finally:
        release_b.set()
        await runner.cleanup()
