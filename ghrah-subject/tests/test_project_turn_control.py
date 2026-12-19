import asyncio
import sqlite3
import tomllib
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest
from agentconf import AgentsConfig
from aiohttp import web
from ghrah_subject.agent_manager_contract import TURN_ACTIONS, manager_browser_grants
from project_execution_fixture import model_edition
from test_project_execution import CONVERSATION, _create_agent, _edition, _wait_delivery

_AGENT = "project/project-agent-"
_SEND = "/api/project-room/messages"
_READ = "/api/project-room/transcript"


def test_browser_and_executor_get_separate_turn_grants():
    project = {f"project_agent_turn_{name}" for name in ("pause", "resume", "abort")}
    core = {name.removeprefix("project_") for name in project}
    assert TURN_ACTIONS == {name: name.removeprefix("project_") for name in project}
    actions, flags = manager_browser_grants(True, project)
    assert set(actions) == project and flags["agent_turn_control"]
    for granted in (core, project - {"project_agent_turn_abort"}, {"agent_turn_completion"}):
        actions, flags = manager_browser_grants(True, granted)
        assert not actions and not flags["agent_turn_control"]

    examples = Path(__file__).parents[2] / "examples"
    for name in (
        "ghrah/distribution.toml",
        "subject-abilities-v2/distribution.toml",
        "subject-abilities.toml",
    ):
        grants = tomllib.loads((examples / name).read_text())["access"]
        controls = {
            action
            for grant in grants
            if grant["subject"] == "subject" and grant["resource"] == "core-abilities"
            for action in grant["actions"]
            if "agent_turn_" in action
        }
        assert controls == core


async def test_agent_slots_hot_resize_with_independent_agents_and_real_model(tmp_path):
    entered = {name: asyncio.Event() for name in ("a1", "a2", "a3", "a4", "a5", "b1", "b2")}
    released = {name: asyncio.Event() for name in entered}

    async def infer(request):
        text = (await request.json())["messages"][-1]["content"]
        entered[text].set()
        await released[text].wait()
        return web.json_response({"choices": [{"message": {"content": f"回复{text}"}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        configure = _AGENT + "execution-configure"

        async with _edition(manifest, {}) as call:
            a, _ = await _create_agent(call, workspace)
            before_start = await call(_AGENT + "get", a)
            assert before_start["runtime"]["wait_reason"] == "agent_offline"
            assert "template_id" not in before_start["core"]
            assert "template_revision" not in before_start["core"]
            other = await call(
                "project/project-create", {"name": "其他项目", "request_id": "other"}
            )
            await call(
                configure,
                {
                    **a,
                    "project_id": other["project_id"],
                    "configured_slots": 2,
                    "expected_revision": 0,
                },
                expected_error="NOT_FOUND",
            )
            await call(
                configure,
                {**a, "configured_slots": 5, "expected_revision": 0},
                expected_error="INVALID_ARGUMENT",
            )
            second = await call(
                _AGENT + "create",
                {
                    "project_id": a["project_id"],
                    "name": "另一个 Agent",
                    "request_id": "agent-b",
                    "template_id": before_start["template_id"],
                    "template_revision": before_start["template_revision"],
                    "abilities": [CONVERSATION],
                },
            )
            b = {**a, "agent_id": second["agent_id"]}

            async def room_for(scope, label):
                room = await call(
                    "project/room-create",
                    {
                        "project_id": scope["project_id"],
                        "name": label,
                        "request_id": label,
                    },
                )
                address = {**scope, "room_id": room["room_id"]}
                branch = await call(
                    _AGENT + "branch-create",
                    {**scope, "name": label, "request_id": f"branch-{label}"},
                )
                await call(
                    "project/room-member-add",
                    {**address, "branch_id": branch["branch_id"], "expected_revision": 0},
                )
                return address

            destinations = {
                name: await room_for(a if name.startswith("a") else b, name) for name in entered
            }
            await call(_AGENT + "start", a)
            await call(_AGENT + "start", b)

            async def update(value, revision):
                return await call(
                    configure, {**a, "configured_slots": value, "expected_revision": revision}
                )

            async def send(name):
                result = await call(
                    _SEND, {**destinations[name], "client_request_id": name, "text": name}
                )
                return result["deliveries"][0]["delivery_id"]

            async def wait_entered(*names):
                await asyncio.wait_for(asyncio.gather(*(entered[name].wait() for name in names)), 5)

            ids = {name: await send(name) for name in entered}
            await wait_entered("a1", "b1")
            assert all(not entered[name].is_set() for name in ("a2", "a3", "a4", "a5", "b2"))
            assert (await update(4, 0))["effective_slots"] == 4
            await wait_entered("a2", "a3", "a4")
            assert all(not entered[name].is_set() for name in ("a5", "b2"))
            assert (await update(2, 1))["effective_slots"] == 2
            state = (await call(_AGENT + "get", a))["runtime"]
            assert (state["turn_slots"], state["occupied_slots"], state["wait_reason"]) == (
                2,
                4,
                "slot_limit",
            )
            await call(
                configure,
                {**a, "configured_slots": 3, "expected_revision": 1},
                expected_error="AGENT_EXECUTION_CONFLICT",
            )
            for name in ("a1", "a2"):
                released[name].set()
                await _wait_delivery(database, ids[name], "completed")
            assert not entered["a5"].is_set()
            released["a3"].set()
            await _wait_delivery(database, ids["a3"], "completed")
            await wait_entered("a5")
            policy_b = (await call(_AGENT + "get", b))["core"]["execution_policy"]
            assert (
                policy_b["configured_slots"],
                policy_b["effective_slots"],
                policy_b["revision"],
            ) == (
                None,
                1,
                0,
            )
            assert not entered["b2"].is_set()
            released["b1"].set()
            await wait_entered("b2")
            assert (await update(None, 2))["effective_slots"] == 1
            for release in released.values():
                release.set()
            for delivery_id in ids.values():
                await _wait_delivery(database, delivery_id, "completed")
            assert (await update(4, 3))["effective_slots"] == 4
            await call(_AGENT + "stop", b)
            b_revision = (await call(_AGENT + "get", b))["revision"]
            await call(_AGENT + "archive", {**b, "expected_revision": b_revision, "archived": True})
            await call(
                configure,
                {**b, "configured_slots": 2, "expected_revision": 0},
                expected_error="AGENT_ARCHIVED",
            )

        async with _edition(manifest, {}) as call:
            policy = (await call(_AGENT + "get", a))["core"]["execution_policy"]
            assert (policy["configured_slots"], policy["effective_slots"], policy["revision"]) == (
                4,
                4,
                4,
            )
    finally:
        for release in released.values():
            release.set()
        await runner.cleanup()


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

        async def read_turn(call, room, delivery_id):
            return next(
                item for item in await transcript(call, room) if item["delivery_id"] == delivery_id
            )

        def _target(turn, request_id):
            return {
                **agent,
                **{
                    key: turn[key]
                    for key in (
                        "room_id",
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
            scope_b = {**agent, "room_id": room_b.room_id, "branch_id": session_b.branch_id}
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
                return result["deliveries"][0]["delivery_id"]

            a = await send(room_a, "first-a", "甲一")
            await asyncio.wait_for(first_a.wait(), 5)
            a_next = await send(room_a, "second-a", "甲二")
            b = await send(room_b, "first-b", "乙一")
            if slots == 2:
                await asyncio.wait_for(first_b.wait(), 5)
            c = await send(room_b, "third-branch", "乙室派生消息", branch_id=fork["branch_id"])
            state = (await call(_AGENT + "get", agent))["runtime"]
            assert state["occupied_slots"] == slots
            assert {turn["delivery_id"] for turn in state["active_turns"]} == (
                {a, b} if slots == 2 else {a}
            )
            original = await read_turn(call, room_a, a)
            assert original["turn_id"] and state["turn_id"] == (
                original["turn_id"] if slots == 1 else None
            )
            assert (await read_turn(call, room_b, c))["state"] == "pending"
            probe = {**agent, "branch_id": original["branch_id"], "room_id": room_a.room_id}
            status = await call(_AGENT + "turn-pause", probe)
            assert status["turn_id"] == original["turn_id"] and not status["changed"]
            assert status["room_id"] == room_a.room_id
            hidden = await call(_AGENT + "turn-pause", probe | {"room_id": room_b.room_id})
            assert hidden == {"state": "idle", "changed": False}
            await call(
                _AGENT + "turn-abort",
                _target(original, "wrong-room") | {"room_id": room_b.room_id},
                expected_error="TURN_NOT_FOUND",
            )
            soft = await call(_AGENT + "turn-pause", {**_target(original, "soft"), "mode": "soft"})
            assert soft["state"] == "pausing" and soft["pause_mode"] == "soft"
            assert soft["room_id"] == room_a.room_id
            assert not cancelled_a.is_set()
            hard = await call(_AGENT + "turn-pause", {**_target(original, "hard"), "mode": "hard"})
            assert hard["state"] in ("pausing", "paused")
            await asyncio.wait_for(cancelled_a.wait(), 5)
            await _wait_delivery(database, a, "paused")
            await asyncio.wait_for(first_b.wait(), 5)
            assert (await read_turn(call, room_b, b))["state"] == "processing"
            release_b.set()
            await _wait_delivery(database, b, "completed")
            await _wait_delivery(database, c, "completed")
            assert (await read_turn(call, room_a, a_next))["state"] == "pending"
            paused = await read_turn(call, room_a, a)

        async with _edition(manifest, {}) as call:
            # 重启后直接用原投递核对继续资格，不先读取聊天历史。
            member = {**agent, "room_id": room_a.room_id}
            left = await call("project/room-member-remove", {**member, "expected_revision": 1})
            assert not left["active"] and left["default_branch_id"] == paused["branch_id"]
            await call(
                _AGENT + "turn-resume",
                _target(paused, "after-exit"),
                expected_error="ROOM_READ_ONLY",
            )
            rejoined = await call(
                "project/room-member-add", {**member, "expected_revision": left["revision"]}
            )
            assert rejoined["active"] and rejoined["default_branch_id"] == paused["branch_id"]
            if slots == 2:
                assert (await read_turn(call, room_a, a))["state"] == "paused"
            runtime = (await call(_AGENT + "get", agent))["runtime"]
            suspended = next(
                t for t in runtime["suspended_turns"] if t["turn_id"] == original["turn_id"]
            )
            assert suspended["room_id"] == room_a.room_id
            if runtime["phase"] == "disabled":
                await call(_AGENT + "start", agent)
            resume = _target(paused, "resume")
            resumed = await call(_AGENT + "turn-resume", resume)
            assert resumed["state"] == "resume_queued"
            await _wait_delivery(database, a, "completed")
            assert not (await call(_AGENT + "turn-resume", resume))["changed"]
            await _wait_delivery(database, a_next, "completed")
            end = await read_turn(call, room_a, a)
            assert (end["turn_id"], end["delivery_id"], end["generation"]) == (
                original["turn_id"],
                a,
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
                await _wait_delivery(database, drift, "paused")
                with AgentsConfig(tmp_path / "agentconf.db") as config:
                    endpoint = config.resolve_model_endpoint("alternate")
                    config.delete_model_endpoint("alternate", expected_revision=endpoint.revision)
                await call(_AGENT + "turn-resume", _target(running, "drift-resume"))
                await _wait_delivery(database, drift, "paused")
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


async def test_control_from_agent_detail_without_transcript(tmp_path: Path) -> None:
    """禁用 Core 历史许可，按 Agent 详情暂停，重启继续，在新默认分支中止另一轮。"""
    entered = {key: asyncio.Event() for key in ("原分支", "新分支")}
    invocations = Counter()
    history = []

    async def infer(request):
        text = (await request.json())["messages"][-1]["content"]
        invocations[text] += 1
        if invocations[text] == 1:
            entered[text].set()
            await asyncio.Event().wait()
        return web.json_response({"choices": [{"message": {"content": "已继续"}}]})

    async def call(action, *args, **kwargs):
        if "transcript" in action:
            history.append(action)
            pytest.fail("控制路径不应读取历史")
        return await http(action, *args, **kwargs)

    async def active(text):
        result = await call(
            _SEND, {**scope, "client_request_id": f"task-{len(invocations)}", "text": text}
        )
        delivery = result["deliveries"][0]["delivery_id"]
        await asyncio.wait_for(entered[text].wait(), 6)
        (turn,) = (await call(_AGENT + "get", agent))["runtime"]["active_turns"]
        assert turn["room_id"] == room.room_id and turn["delivery_id"] == delivery
        assert turn["position"] == 0 and turn["generation"] == 1 and turn["instance_id"]
        return turn

    def target(turn, key):
        return {
            **scope,
            "request_id": key,
            **{
                k: turn[k]
                for k in ("turn_id", "delivery_id", "branch_id", "instance_id", "generation")
            },
        }

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        original = manifest.read_text()
        assert original.count('"room_transcript_read",') == 1
        manifest.write_text(original.replace('"room_transcript_read",', ""))
        database = tmp_path / "core/core.sqlite3"
        subject = tmp_path / "subject/project.sqlite3"
        async with _edition(manifest, {}) as http:
            agent, ((room, branch), (_, other)) = await _create_agent(call, None)
            scope = {**agent, "room_id": room.room_id}
            await call(_AGENT + "start", agent)
            with closing(sqlite3.connect(subject, isolation_level=None)) as db:
                db.execute("""CREATE TRIGGER no_turn_backfill BEFORE UPDATE OF turn_id ON room_turns
                              BEGIN SELECT RAISE(ABORT,'unexpected confirmation'); END""")
                first = await active("原分支")
                assert first["branch_id"] == branch.branch_id
                await call(
                    "/api/project-room/default-branch",
                    {**scope, "branch_id": other.branch_id, "expected_revision": 1},
                )
                probe = await call(_AGENT + "turn-pause", {**scope, "branch_id": branch.branch_id})
                assert probe["turn_id"] == first["turn_id"] and not probe["changed"]
                assert db.execute("SELECT turn_id FROM room_turns").fetchall() == [(None,)]
            await call(_AGENT + "turn-pause", {**target(first, "pause"), "mode": "hard"})
            await _wait_delivery(database, first["delivery_id"], "paused")
        async with _edition(manifest, {}) as http:
            runtime = (await call(_AGENT + "get", agent))["runtime"]
            (paused,) = runtime["suspended_turns"]
            assert paused["room_id"] == room.room_id and target(paused, "r") == target(first, "r")
            if runtime["phase"] == "disabled":
                await call(_AGENT + "start", agent)
            await call(_AGENT + "turn-resume", target(paused, "resume"))
            assert (
                await _wait_delivery(database, paused["delivery_id"], "completed")
                == first["turn_id"]
            )
            second = await active("新分支")
            assert second["branch_id"] == other.branch_id and first["turn_id"] != second["turn_id"]
            stopped = await call(_AGENT + "turn-abort", target(second, "abort"))
            assert stopped["room_id"] == room.room_id and stopped["state"] == "interrupted"
            await _wait_delivery(database, second["delivery_id"], "interrupted")
            with closing(sqlite3.connect(subject)) as db:
                assert db.execute("SELECT turn_id FROM room_turns").fetchall() == [(None,), (None,)]
            assert history == [] and invocations == {"原分支": 2, "新分支": 1}
    finally:
        await runner.cleanup()
