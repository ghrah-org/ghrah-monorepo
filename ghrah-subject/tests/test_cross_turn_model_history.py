"""按 HTTP 端点实际收到的请求核对跨轮工具历史、分组和窗口估算。"""

import json
import sqlite3
from contextlib import closing

import pytest
from agentconf import AgentsConfig
from aiohttp import web
from ghrah_kernel.payloads import encode_payload
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _AGENT, _READ_REF, _SEND, _function, _reply


@pytest.mark.parametrize("responses", [False, True], ids=["chat", "responses"])
async def test_next_turn_http_includes_the_entire_previous_exchange(tmp_path, responses):
    requests = []
    ids = ["first", "second"]
    path = "/v1/responses" if responses else "/v1/chat/completions"

    async def infer(request):
        requests.append(await request.json())
        if len(requests) == 1:
            if not responses:
                return _reply(text="正在检查", calls=[_function(key) for key in ids])
            output = [{"type": "message", "content": [{"type": "output_text", "text": "正在检查"}]}]
            output.extend(
                {"type": "function_call", "call_id": key, "name": "branch_info", "arguments": "{}"}
                for key in ids
            )
            return web.json_response({"output": output})
        if responses:
            return web.json_response(
                {
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "完成"}]}
                    ]
                }
            )
        return _reply(text="完成")

    app = web.Application()
    app.router.add_post(path, infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        with AgentsConfig(tmp_path / "agentconf.db") as config:
            config.create_model_endpoint(
                "test-provider",
                "cross-turn",
                "cross-turn",
                "openai.responses" if responses else "openai.chat_completions",
            )
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, branch), _) = await _create_agent(call, None)
            scope = {**agent, "room_id": room.room_id, "branch_id": branch.branch_id}
            await call(_AGENT + "ability-grant", {**agent, "ref": _READ_REF})
            await call(_AGENT + "ability-bind", {**agent, "ref": _READ_REF, "name": "branch_info"})
            baseline = await call(_AGENT + "branch-configuration", scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "expected_head": baseline["head_node_id"],
                    "request_id": "endpoint",
                    "configuration": {
                        **baseline["configuration"],
                        "model_endpoint": "cross-turn",
                        "model_options": {
                            "tools": True,
                            "context_window_tokens": 32000,
                            "max_output_tokens": 1024,
                        },
                    },
                },
            )
            await call(_AGENT + "start", agent)
            for key, text in [("one", "查看两次"), ("two", "继续")]:
                result = await call(
                    _SEND,
                    {
                        **agent,
                        "room_id": room.room_id,
                        "client_request_id": key,
                        "text": text,
                    },
                )
                turn = await _wait_delivery(database, result["deliveries"][0]["delivery_id"])
                await _wait_state(database, turn, "completed")
            with closing(sqlite3.connect(database)) as db:
                budget = db.execute(
                    """SELECT estimated_input_tokens, context_window_tokens, reserved_output_tokens
                       FROM branch_context_observations WHERE branch_id=?""",
                    (branch.branch_id,),
                ).fetchone()
                assert db.execute("SELECT count(*) FROM managed_tool_calls").fetchone() == (2,)
    finally:
        await runner.cleanup()

    assert len(requests) == 3
    body = requests[2]
    key = "input" if responses else "messages"
    items = body[key]
    assert items == [
        *requests[1][key],
        {"role": "assistant", "content": "完成"},
        {"role": "user", "content": "继续"},
    ]
    assert items[: len(requests[0][key])] == requests[0][key]
    assert items[-7 if responses else -5]["content"] == "正在检查"
    if responses:
        assert body["instructions"] == "采用项目模型" and body["store"] is False
        assert [i["type"] for i in items[-6:-2]] == ["function_call"] * 2 + [
            "function_call_output"
        ] * 2
        assert [i["call_id"] for i in items[-6:-2]] == ids * 2
        assert [i["arguments"] for i in items[-6:-4]] == ["{}", "{}"]
        values = [json.loads(i["output"]) for i in items[-4:-2]]
    else:
        assert items[0] == {"role": "system", "content": "采用项目模型"}
        assert items[-5]["tool_calls"] == [_function(k) for k in ids]
        assert [i["tool_call_id"] for i in items[-4:-2]] == ids
        values = [json.loads(i["content"]) for i in items[-4:-2]]
    assert all(v["agent"]["branch_id"] == branch.branch_id for v in values)
    visible = {k: body[k] for k in (key, "tools", "instructions") if k in body}
    overhead = 16 + 8 * (len(items) + len(body["tools"]) + int(responses))
    assert budget == (len(encode_payload(visible)) + overhead, 32000, 1024)
