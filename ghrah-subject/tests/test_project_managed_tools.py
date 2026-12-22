import asyncio
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from ghrah.legacy.ability.records import BoundTool, ToolRef, ToolSpec
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.chat.actor import Message, ModelError
from ghrah.legacy.chat.content import ContentBlock
from ghrah.project_runtime.project_model import ProjectTextModel
from ghrah_kernel.payloads import encode_payload
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state

_AGENT = "project/project-agent-"
_SEND = "/api/project-room/messages"
_READ = "/api/project-room/transcript"
_READ_REF = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
_EFFECT_REF = {**_READ_REF, "member": "end_task"}


def _function(call_id, name="branch_info", arguments="{}"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _reply(*, text=None, calls=()):
    message = {"content": text}
    if calls:
        message["tool_calls"] = calls
    return web.json_response(
        {
            "choices": [{"message": message}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        }
    )


async def test_real_managed_tool_batch_survives_pause_restart_and_keeps_live_scope(tmp_path):
    following, cancelled, revoke_waiting, revoke_release = (asyncio.Event() for _ in range(4))
    requests = []

    async def infer(request):
        body = await request.json()
        requests.append((request.path, body))
        messages = body.get("messages", body.get("input"))
        if request.path == "/alternate/v1/responses":
            assert [tool["name"] for tool in body["tools"]] == ["branch_info"]
            return web.json_response(
                {
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "文本"}]}
                    ]
                }
            )
        if messages[-1]["role"] != "tool":
            prompt = messages[-1]["content"]
            if prompt in ("未选择", "已禁用工具调用"):
                assert "tools" not in body
                return _reply(text="纯文本")
            assert [item["function"]["name"] for item in body["tools"]] == ["branch_info"]
            assert body["tools"][0]["function"]["parameters"]["type"] == "object"
            if prompt == "撤销测试":
                revoke_waiting.set()
                await revoke_release.wait()
                return _reply(calls=[_function("revoked")])
            if prompt == "拒绝参数":
                return _reply(
                    calls=[
                        _function("bad", arguments='{"session_id":"other"}'),
                        _function("effect", name="end_task"),
                    ]
                )
            return _reply(text="查询会话", calls=[_function("call_a"), _function("call_b")])
        start = max(i for i, item in enumerate(messages) if item["role"] == "user")
        ids = [item["tool_call_id"] for item in messages[start:] if item["role"] == "tool"]
        if ids == ["bad", "effect"]:
            assert messages[start - 1] == {"role": "assistant", "content": "已读取"}
            assert [item["tool_call_id"] for item in messages[start - 3 : start - 1]] == [
                "call_a",
                "call_b",
            ]
            assert messages[start - 4]["content"] == "查询会话"
            assert [c["id"] for c in messages[start - 4]["tool_calls"]] == ["call_a", "call_b"]
            assert all(
                json.loads(i["content"])["agent"]["branch_id"]
                for i in messages[start - 3 : start - 1]
            )
        if ids == ["revoked"]:
            assert json.loads(messages[-1]["content"]) == {"error": "ABILITY_DENIED"}
        elif ids == ["bad", "effect"]:
            assert [json.loads(item["content"]) for item in messages[-2:]] == [
                {"error": "INVALID_TOOL_ARGUMENTS"},
                {"error": "ABILITY_DENIED"},
            ]
        else:
            assert ids == ["call_a", "call_b"]
            assert [item["id"] for item in messages[-3]["tool_calls"]] == ids
            assert messages[-3]["content"] == "查询会话"
            assert all(json.loads(item["content"])["agent"]["branch_id"] for item in messages[-2:])
            if not following.is_set():
                following.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
        return _reply(text="已读取")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    app.router.add_post("/alternate/v1/responses", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        with AgentsConfig(tmp_path / "agentconf.db") as config:
            config.create_model_endpoint(
                "other-provider", "responses-tools", "text", "openai.responses"
            )
            profile = config.catalog_create(
                CapabilityProfile(
                    model_key="local/no-tools",
                    display_name="Text",
                    supports_function_calling=False,
                )
            )
            config.create_model_endpoint(
                "test-provider",
                "no-tools",
                "text",
                "openai.chat_completions",
                capabilities_key=profile.model_key,
            )
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"

        async def send(call, room, key, text):
            result = await call(
                _SEND,
                {**agent, "room_id": room.room_id, "client_request_id": key, "text": text},
            )
            return await _wait_delivery(database, result["deliveries"][0]["delivery_id"])

        async def read_turn(call, room, turn_id):
            transcript = await call(_READ, {"project_id": room.project_id, "room_id": room.room_id})
            return next(turn for turn in transcript["turns"] if turn["turn_id"] == turn_id)

        async def branch(call, room, session):
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            (item,) = (await call(_AGENT + "chain-branches", scope))["items"]
            return {**scope, "branch_id": item["branch_id"]}

        async def configure(call, scope, key, **changes):
            baseline = await call(_AGENT + "branch-configuration", scope)
            return await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "expected_head": baseline["head_node_id"],
                    "request_id": key,
                    "configuration": {**baseline["configuration"], **changes},
                },
            )

        async with _edition(manifest, {}) as call:
            agent, ((room, session), (other, other_session)) = await _create_agent(call, workspace)
            for ref in (_READ_REF, _EFFECT_REF):
                await call(_AGENT + "ability-grant", {**agent, "ref": ref})
                await call(_AGENT + "ability-bind", {**agent, "ref": ref, "name": ref["member"]})
            scope = await branch(call, room, session)
            other_scope = await branch(call, other, other_session)
            selection = {
                "abilities": [_READ_REF, _EFFECT_REF],
                "tool_mode": "override",
                "bindings": [{"name": _READ_REF["member"], "ref": _READ_REF}],
            }
            await configure(call, scope, "selected", **selection)
            await configure(
                call, other_scope, "unselected", tool_mode="override", abilities=[], bindings=[]
            )
            await call(_AGENT + "start", agent)
            text = await send(call, other, "unselected", "未选择")
            await _wait_state(database, text, "completed")
            await configure(
                call, other_scope, "other-provider", model_endpoint="responses-tools", **selection
            )
            text_provider = await send(call, other, "other-provider", "兼容文本接口")
            await _wait_state(database, text_provider, "completed")
            await configure(
                call, other_scope, "disabled-provider", model_endpoint="no-tools", **selection
            )
            text_disabled = await send(call, other, "disabled-provider", "已禁用工具调用")
            await _wait_state(database, text_disabled, "completed")
            endpoint_limited = await call(_AGENT + "branch-configuration", other_scope)
            assert endpoint_limited["tool_resolution"]["declaration_limit"] == (
                "ENDPOINT_TOOLS_UNSUPPORTED"
            )
            assert endpoint_limited["last_claim"]["declarations"] == []

            turn_id = await send(call, room, "tool", "读取两次")
            await asyncio.wait_for(following.wait(), 5)
            turn = await read_turn(call, room, turn_id)
            completed_tools = [
                {"call_id": call_id, "name": "branch_info", "state": "completed", "error": None}
                for call_id in ("call_a", "call_b")
            ]
            assert turn["tool_calls"] == completed_tools
            assert "tool_calls" not in await read_turn(call, other, text)
            target = {
                **scope,
                **{
                    key: turn[key]
                    for key in ("turn_id", "delivery_id", "generation", "instance_id")
                },
            }
            await call(
                _AGENT + "turn-pause", {**target, "request_id": "pause-tools", "mode": "hard"}
            )
            await asyncio.wait_for(cancelled.wait(), 5)
            await _wait_state(database, turn_id, "paused")

        async with _edition(manifest, {}) as call:
            if (await call(_AGENT + "get", agent))["runtime"]["phase"] == "disabled":
                await call(_AGENT + "start", agent)
            resume = {**target, "request_id": "resume-tools"}
            assert (await call(_AGENT + "turn-resume", resume))["changed"]
            await _wait_state(database, turn_id, "completed")
            assert not (await call(_AGENT + "turn-resume", resume))["changed"]
            await call(
                _AGENT + "turn-abort",
                {**target, "request_id": "stale"},
                expected_error="STALE_DELIVERY",
            )
            replayed_turn = await read_turn(call, room, turn_id)
            assert replayed_turn["reply"]["text"] == "已读取"
            assert replayed_turn["tool_calls"] == completed_tools
            history = await call(_AGENT + "chain-history", scope)
            tools = [
                (item["kind"], item["call_id"], item["execution_generation"])
                for item in reversed(history["items"])
                if item["kind"].startswith("tool_")
            ]
            assert tools == [
                ("tool_returned", "call_a", 1),
                ("tool_returned", "call_b", 1),
            ]
            progress = await call(_AGENT + "chain-turn", {**scope, "turn_id": turn_id})
            steps = progress["steps"]
            while cursor := progress["next_before"]:
                progress = await call(
                    _AGENT + "chain-turn", {**scope, "turn_id": turn_id, "before_step": cursor}
                )
                steps = progress["steps"] + steps
            assert len({s["event_id"] for s in steps}) == len(steps)
            assert [int(s["position"]) for s in steps] == sorted(int(s["position"]) for s in steps)
            assert [
                (s["kind"], s["tool_name"], bool(s["node_id"]))
                for s in steps
                if s["kind"].startswith("tool_")
            ] == [
                ("tool_requested", "branch_info", False),
                ("tool_received", "branch_info", False),
                ("tool_returned", "branch_info", True),
                ("tool_requested", "branch_info", False),
                ("tool_received", "branch_info", False),
                ("tool_returned", "branch_info", True),
            ]

            invalid = await send(call, room, "invalid", "拒绝参数")
            await _wait_state(database, invalid, "completed")
            assert (await read_turn(call, room, invalid))["tool_calls"] == [
                {
                    "call_id": "bad",
                    "name": "branch_info",
                    "state": "failed",
                    "error": "INVALID_TOOL_ARGUMENTS",
                },
                {
                    "call_id": "effect",
                    "name": "end_task",
                    "state": "failed",
                    "error": "ABILITY_DENIED",
                },
            ]
            revoked = await send(call, room, "revoked", "撤销测试")
            await asyncio.wait_for(revoke_waiting.wait(), 5)
            await call(_AGENT + "ability-revoke", {**agent, "ref": _READ_REF})
            await call(_AGENT + "ability-grant", {**agent, "ref": _READ_REF})
            await call(_AGENT + "ability-bind", {**agent, "ref": _READ_REF, "name": "branch_info"})
            revoke_release.set()
            await _wait_state(database, revoked, "completed")
            with closing(sqlite3.connect(database)) as db:
                rows = db.execute(
                    """SELECT call_id, model_step, position, model_generation, execution_generation,
                              state, error_code FROM managed_tool_calls
                       WHERE turn_id = ? ORDER BY model_step, position""",
                    (turn_id,),
                ).fetchall()
                assert rows == [
                    ("call_a", 1, 0, 1, 1, "returned", None),
                    ("call_b", 1, 1, 1, 1, "returned", None),
                ]
                assert db.execute(
                    "SELECT error_code FROM managed_tool_calls WHERE turn_id = ?", (revoked,)
                ).fetchone() == ("ABILITY_DENIED",)
                assert db.execute(
                    "SELECT COUNT(input_tokens) FROM model_usage WHERE turn_id = ?", (turn_id,)
                ).fetchone() == (2,)
        followups = [
            body
            for _, body in requests
            if body.get("messages", [{}])[-1].get("tool_call_id") == "call_b"
        ]
        assert len(followups) == 2 and followups[0] == followups[1]
    finally:
        await runner.cleanup()


async def test_real_managed_tool_counts_do_not_limit_a_model_step_or_turn(tmp_path):
    first = [f"first-{index}" for index in range(10)]
    second = [f"second-{index}" for index in range(3)]
    observations = {}

    async def infer(request):
        messages = (await request.json())["messages"]
        start = max(index for index, item in enumerate(messages) if item["role"] == "user")
        prompt = messages[start]["content"]
        ids = [item["tool_call_id"] for item in messages[start + 1 :] if item["role"] == "tool"]
        observations.setdefault(prompt, []).append(ids)
        if not ids:
            return _reply(calls=[_function(call_id) for call_id in first])
        if prompt == "重复调用":
            return _reply(calls=[_function(first[0])])
        if ids == first:
            return _reply(calls=[_function(call_id) for call_id in second])
        assert ids == [*first, *second]
        return _reply(text="全部工具已完成")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, session), _) = await _create_agent(call, workspace)
            await call(_AGENT + "ability-grant", {**agent, "ref": _READ_REF})
            await call(_AGENT + "ability-bind", {**agent, "ref": _READ_REF, "name": "branch_info"})
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            scope["branch_id"] = branch["branch_id"]
            await call(_AGENT + "start", agent)

            async def send(key, prompt, state):
                result = await call(
                    _SEND,
                    {**agent, "room_id": room.room_id, "client_request_id": key, "text": prompt},
                )
                turn_id = await _wait_delivery(database, result["deliveries"][0]["delivery_id"])
                await _wait_state(database, turn_id, state)
                transcript = await call(
                    _READ, {"project_id": room.project_id, "room_id": room.room_id}
                )
                return next(turn for turn in transcript["turns"] if turn["turn_id"] == turn_id)

            result = await send("multi-batch", "多批调用", "completed")
            assert result["reply"]["text"] == "全部工具已完成"
            assert result["tool_calls"] == [
                {"call_id": key, "name": "branch_info", "state": "completed", "error": None}
                for key in [*first, *second]
            ]
            assert observations["多批调用"] == [[], first, [*first, *second]]

            duplicate = await send("duplicate", "重复调用", "failed")
            assert duplicate["error"] == "INVALID_TOOL_SEQUENCE"
            assert [item["call_id"] for item in duplicate["tool_calls"]] == first
            assert observations["重复调用"] == [[], first]

            baseline = await call(_AGENT + "branch-configuration", scope)
            assert baseline["configuration"]["max_iterations"] == -1
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "expected_head": baseline["head_node_id"],
                    "request_id": "single-model-request",
                    "configuration": {**baseline["configuration"], "max_iterations": 1},
                },
            )
            limited = await send("limited", "限制模型请求", "failed")
            assert limited["error"] == "TURN_BUDGET_EXHAUSTED"
            assert [item["call_id"] for item in limited["tool_calls"]] == first
            assert observations["限制模型请求"] == [[]]
    finally:
        await runner.cleanup()


async def test_model_input_budget_measures_the_actual_utf8_ipc_envelope(monkeypatch):
    request = None

    class Assets:
        @contextmanager
        def lease(self, claim, domain, messages):
            assert messages[0].room == ("p", "r")
            yield "a" * 32

    class Claim:
        turn = SimpleNamespace(
            turn_id="turn",
            delivery=SimpleNamespace(
                branch_id="branch", delivery_id="delivery", execution_generation=2, exclusive=True
            ),
        )
        configuration = SimpleNamespace(source_node_id="revision")

    class Caller:
        open_receipt = AsyncMock(return_value={"handle_id": "handle", "domain_id": "domain"})
        close = AsyncMock()

    model = ProjectTextModel(
        Caller(), "/model", "domain", AgentRun("agent", "run"), Assets(), "endpoint", Claim()
    )
    model.supports_tool_calls = True

    async def infer(handle, payload):
        nonlocal request
        assert handle == "handle"
        request = payload
        return {"text": "完成"}

    monkeypatch.setattr(model, "_infer", infer)
    inputs = (
        Message("user", "中文", (ContentBlock("image", "attachment"),), ("p", "r")),
        ToolCall("call", "branch_info", {"文字": "值"}),
        ToolResult("call", {"内容": "结果"}),
    )
    tools = (
        BoundTool(
            "binding",
            "branch_info",
            ToolRef(**_READ_REF),
            ToolSpec("branch_info", "读取会话", {"type": "object"}),
        ),
    )
    measured = model.measure_input(inputs, tools, "call_id")
    assert request is None
    assert (await model.step_for_turn(inputs, tools, "call_id")).text == "完成"
    assert request["attachment_token"] == "a" * 32
    assert request["tools"][0]["parameters"] == {"type": "object"}
    assert request["messages"][1]["tool_call"]["arguments"] == {"文字": "值"}
    assert request["messages"][2]["tool_result"]["value"] == {"内容": "结果"}
    assert measured.encoded_bytes == len(encode_payload(request))
    assert measured.fits_ipc and measured.fits_model_context is None

    prompt = inputs[0]
    padding = "x" * (measured.ipc_limit_bytes - measured.encoded_bytes)
    at_limit = (replace(prompt, text=prompt.text + padding), *inputs[1:])
    too_large = (replace(prompt, text=prompt.text + padding + "x"), *inputs[1:])
    exact = model.measure_input(at_limit, tools, "call_id")
    assert exact.encoded_bytes == measured.ipc_limit_bytes and exact.fits_ipc
    assert (await model.step_for_turn(at_limit, tools, "call_id")).text == "完成"
    assert len(encode_payload(request)) == exact.encoded_bytes
    over = model.measure_input(too_large, tools, "call_id")
    assert over.encoded_bytes == measured.ipc_limit_bytes + 1 and not over.fits_ipc
    with pytest.raises(ModelError, match="MODEL_INPUT_TOO_LARGE"):
        await model.step_for_turn(too_large, tools, "call_id")
    assert Caller.open_receipt.await_count == 2
