"""普通受管 Agent 的 Ask 通过独立 Message 许可读取与答复。"""

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from uuid import uuid4

import pytest
from aiohttp import web
from ghrah.agents.ask import ASK
from ghrah_kernel.client import RemoteError
from test_agent_management import CREATE, MESSAGES, PATH, _distribution, _reject
from test_core_runtime import _core_host

READ = "read_human_input"
RESPOND = "respond_human_input"
QUESTIONS = [{"id": "destination", "kind": "text", "prompt": "去哪里？"}]
ANSWERS = [{"id": "destination", "text": "上海"}]
DELEGATE = 'human_input_responders = {operator = ["responder"]}'


@pytest.fixture
async def ask_model():
    calls, results = [], []

    async def model(request):
        body = await request.json()
        last = body["messages"][-1]
        if last["role"] == "tool":
            results.append((last["tool_call_id"], json.loads(last["content"])))
            message = {"content": "查询完成"}
        elif last["content"] == "询问目的地":
            calls.append([t["function"]["name"] for t in body["tools"]])
            message = {
                "tool_calls": [
                    {
                        "id": "original-ask",
                        "type": "function",
                        "function": {
                            "name": "ask",
                            "arguments": json.dumps({"questions": QUESTIONS}),
                        },
                    }
                ]
            }
        else:
            message = {"content": "另一分支正常运行"}
        return web.json_response({"choices": [{"message": message}]})

    app = web.Application()
    app.router.add_post("/chat", model)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{server.addresses[0][1]}/chat", calls, results
    finally:
        await server.cleanup()


async def _start(client, instance):
    agents = await client.open(PATH)
    messages = await client.open(MESSAGES)
    ask = {**asdict(ASK), "kind": "operation", "default_binding": "ask"}
    create = CREATE | {"abilities": [CREATE["abilities"][0], ask]}
    created = await client.call(agents, "agent_create", create)
    agent = {"agent_id": created["agent_id"]}
    state = await client.call(agents, "agent_get", agent)
    await client.call(
        agents, "agent_start", agent | {"instance_id": instance, "expected_revision": 0}
    )
    return agents, messages, agent | {"branch_id": state["default_branch_id"]}


async def _send(client, handle, branch, text="询问目的地"):
    payload = {"client_request_id": uuid4().hex, "targets": [branch], "text": text}
    receipt = await client.call(handle, "message_send", payload)
    return {"message_id": receipt["message_id"]}


async def _wait(client, handle, query, *, resumed=False):
    async with asyncio.timeout(8):
        while True:
            item = await client.call(handle, "message_get", query)
            turn = item.get("turn")
            if turn and turn["state"] in ("completed", "aborted", "failed", "interrupted"):
                return turn
            if turn and not resumed and turn["state"] == "paused":
                return turn
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("can_read", [True, False], ids=["read-and-answer", "answer-only"])
async def test_delegated_ask_survives_restart_and_resumes_once(tmp_path, ask_model, can_read):
    url, calls, results = ask_model
    actions = [READ, RESPOND] if can_read else [RESPOND]
    dist = _distribution(
        tmp_path,
        url,
        operator_extra=[READ],
        responder_actions=actions,
        core_settings=DELEGATE,
    )
    async with _core_host(dist) as (manager, connect):
        owner = await connect("operator", "peer")
        agents, messages, branch = await _start(owner, "first")
        query = await _send(owner, messages, branch)
        turn = await _wait(owner, messages, query)
        assert (turn["state"], turn["error"]) == ("paused", "WAITING_HUMAN_INPUT")
        target = branch | {"turn_id": turn["turn_id"]}
        by_turn = {"turn_id": turn["turn_id"]}
        assert (await owner.call(messages, "message_get", by_turn))["turn"] == turn
        request = await owner.call(messages, READ, target)
        assert request["prompt"] == {"questions": QUESTIONS}
        assert request["call_id"] == "original-ask" and request["status"] == "pending"
        assert not results
        with pytest.raises(RemoteError) as denied:
            await owner.open(MESSAGES, actions=[RESPOND])
        assert denied.value.code == "ACCESS_DENIED"

        other = await owner.call(
            agents,
            "agent_branch_create",
            {"agent_id": branch["agent_id"], "name": "other", "request_id": "other"},
        )
        second = branch | {"branch_id": other["branch_id"]}
        plain = await _send(owner, messages, second, "普通文本")
        assert (await _wait(owner, messages, plain))["reply"]["text"] == "另一分支正常运行"

        await manager.stop("core-abilities")
        await manager.start("core-abilities")
        _, messages, recovered = await _start(owner, "second")
        assert recovered == branch
        assert await owner.call(messages, READ, target) == request
        responder = await connect("responder", "peer")
        handle = await responder.open(MESSAGES, actions=actions)
        if can_read:
            assert await responder.call(handle, READ, target) == request
        else:
            with pytest.raises(RemoteError) as denied:
                await responder.open(MESSAGES, actions=[READ])
            assert denied.value.code == "ACCESS_DENIED"
        payload = target | {"request_id": request["request_id"], "answers": ANSWERS}
        for change, code in (
            (second, "NOT_FOUND"),
            ({"turn_id": "wrong"}, "NOT_FOUND"),
            ({"request_id": "wrong"}, "NOT_FOUND"),
            ({"agent_id": "wrong"}, "AGENT_NOT_FOUND"),
            ({"answers": []}, "INVALID_ARGUMENT"),
            ({"principal": "operator"}, "INVALID_ARGUMENT"),
            ({"kind": "workspace_write"}, "INVALID_ARGUMENT"),
        ):
            await _reject(responder, handle, RESPOND, payload | change, code)
        assert await owner.call(messages, READ, target) == request
        receipts = await asyncio.gather(
            *(responder.call(handle, RESPOND, payload) for _ in range(2))
        )
        assert receipts == [{"request_id": request["request_id"], "status": "responded"}] * 2
        await _reject(
            responder, handle, RESPOND, payload | {"answers": None}, "IDEMPOTENCY_CONFLICT"
        )
        resumed = await _wait(owner, messages, query, resumed=True)
        assert (await owner.call(messages, "message_get", by_turn))["turn"] == resumed
        assert resumed["turn_id"] == turn["turn_id"] and resumed["generation"] == 2
        assert resumed["reply"]["text"] == "查询完成"
        assert (await owner.call(messages, READ, target))["status"] == "responded"
        assert calls == [["ask"]]
        assert results == [("original-ask", {**receipts[0], "answers": ANSWERS})]
        with closing(sqlite3.connect(tmp_path / "core/core.sqlite3")) as db:
            ((call_id, state, result),) = db.execute(
                "SELECT call_id, state, result FROM managed_tool_calls WHERE turn_id = ?",
                (turn["turn_id"],),
            ).fetchall()
        assert (call_id, state, json.loads(result)) == ("original-ask", "returned", results[0][1])


@pytest.mark.parametrize(
    ("owner_actions", "peer_actions", "settings"),
    [([READ], [READ, RESPOND], ""), ([READ], [READ], DELEGATE), ([], [RESPOND], DELEGATE)],
    ids=["not-delegated", "no-responder", "no-reader"],
)
async def test_no_matching_answer_channel_never_pauses(
    tmp_path, ask_model, owner_actions, peer_actions, settings
):
    url, calls, results = ask_model
    dist = _distribution(
        tmp_path,
        url,
        operator_extra=owner_actions,
        responder_actions=peer_actions,
        core_settings=settings,
    )
    async with _core_host(dist) as (_, connect):
        owner = await connect("operator", "peer")
        _, messages, branch = await _start(owner, "first")
        turn = await _wait(owner, messages, await _send(owner, messages, branch))
        assert turn["state"] == "completed"
        assert calls == [["ask"]]
        assert results == [("original-ask", {"error": "HUMAN_INPUT_UNAVAILABLE"})]
        target = branch | {"turn_id": turn["turn_id"]}
        if READ in owner_actions:
            await _reject(owner, messages, READ, target, "NOT_FOUND")


async def test_owner_cancels_ask_without_granting_other_owners_access(tmp_path, ask_model):
    url, _, results = ask_model
    dist = _distribution(
        tmp_path, url, operator_extra=[READ, RESPOND], responder_actions=[READ, RESPOND]
    )
    async with _core_host(dist) as (_, connect):
        owner = await connect("operator", "peer")
        _, messages, branch = await _start(owner, "first")
        query = await _send(owner, messages, branch)
        turn = await _wait(owner, messages, query)
        target = branch | {"turn_id": turn["turn_id"]}
        request = await owner.call(messages, READ, target)
        payload = target | {"request_id": request["request_id"], "answers": None}
        other = await connect("responder", "peer")
        handle = await other.open(MESSAGES)
        await _reject(other, handle, READ, target, "AGENT_NOT_FOUND")
        await _reject(other, handle, RESPOND, payload, "AGENT_NOT_FOUND")
        receipt = await owner.call(messages, RESPOND, payload)
        assert receipt == {"request_id": request["request_id"], "status": "cancelled"}
        assert (await _wait(owner, messages, query, resumed=True))["state"] == "completed"
        assert results == [("original-ask", receipt)]
