import json
from base64 import b64decode
from contextlib import asynccontextmanager

from aiohttp import web
from ghrah_subject.template_models import TemplateContent
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _READ_REF, _function, _reply

_AGENT = "project/project-agent-"
_SEND = "/api/project-room/messages"
_READ = "/api/project-room/transcript"


def test_template_retains_all_distinct_default_bindings():
    members = [
        {**_READ_REF, "member": f"op_{i}", "kind": "operation", "default_binding": f"tool_{i}"}
        for i in range(65)
    ]
    template = TemplateContent.model_validate({"abilities": members})
    assert template.model_dump()["abilities"] == members


@asynccontextmanager
async def _project(tmp_path, model):
    app = web.Application()
    app.router.add_post("/v1/chat/completions", model)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        async with _edition(manifest, {}) as call:
            agent, rooms = await _create_agent(call, None)
            await call(_AGENT + "start", agent)
            yield call, agent, rooms, tmp_path / "core/core.sqlite3"
    finally:
        await runner.cleanup()


async def test_room_long_text_and_blocks_round_trip_without_duplicate_delivery(tmp_path):
    prompts = []

    async def model(request):
        prompts.append((await request.json())["messages"][-1]["content"])
        return _reply(text="收到")

    async with _project(tmp_path, model) as (call, agent, rooms, database):
        for n, (room, _) in enumerate(rooms):
            address = {"project_id": room.project_id, "room_id": room.room_id}
            args = {**agent, **address, "client_request_id": f"long{n}"}
            if n == 0:
                text = "中" * 12500 + '"'
                args["text"] = text
                rejected = await call(
                    _SEND, {**args, "text": "x" * 70000}, expected_error="TOO_LARGE"
                )
                assert rejected["effect"] == "NOT_DISPATCHED"
            else:
                parts = ['"' * 2047, "中" * 2000]
                text = "\n".join(parts)
                args["blocks"] = [{"type": "text", "text": part} for part in parts]
            first = await call(_SEND, args)
            delivery = first["deliveries"][0]["delivery_id"]
            turn = await _wait_delivery(database, delivery)
            await _wait_state(database, turn, "completed")
            repeated = await call(_SEND, args)
            assert repeated["deliveries"][0]["delivery_id"] == delivery
            assert len(prompts) == n + 1 and prompts[-1] == text
            (item,) = (await call(_READ, address))["turns"]
            if n == 0:
                assert item["detail_pending"]
                detail = {"agent_id": agent["agent_id"], "delivery_id": delivery, "offset": 0}
                payload = bytearray()
                while True:
                    chunk = await call(_READ, {**address, "detail": detail})
                    payload.extend(b64decode(chunk["data"]))
                    if chunk["next_offset"] is None:
                        break
                    detail.update(offset=chunk["next_offset"], version=chunk["version"])
                item = json.loads(payload)
            assert item["text"] == text
            if n:
                assert item["blocks"] == args["blocks"]


async def test_all_default_aliases_reach_model_alongside_discovery(tmp_path):
    declarations = []
    results = []

    async def model(request):
        body = await request.json()
        declarations.append([tool["function"]["name"] for tool in body["tools"]])
        last = body["messages"][-1]
        if last["role"] == "tool":
            results.append(json.loads(last["content"]))
        elif last["content"] == "search":
            return _reply(calls=[_function("last", name="alias65")])
        return _reply(text="收到")

    async with _project(tmp_path, model) as (call, agent, rooms, database):
        room, branch = rooms[0]
        grant = {**agent, "ref": _READ_REF}
        await call(_AGENT + "ability-grant", grant)
        names = [f"alias{i:02}" for i in range(1, 66)]
        for name in reversed(names):
            await call(_AGENT + "ability-bind", {**grant, "name": name})
        with_search = [*names, "search_tools"]
        for key, expected in (("plain", names), ("search", with_search)):
            if key == "search":
                ref = {**_READ_REF, "version": "0.2.0", "member": "search_tools"}
                await call(_AGENT + "ability-grant", {**agent, "ref": ref})
            scope = {**agent, "room_id": room.room_id, "branch_id": branch.branch_id}
            receipt = await call(_SEND, {**scope, "client_request_id": key, "text": key})
            turn = await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])
            await _wait_state(database, turn, "completed")
            assert declarations[-1] == expected
            state = await call(_AGENT + "branch-configuration", scope)
            assert [row["name"] for row in state["tools"] if row["declared"]] == expected
        assert declarations == [names, with_search, with_search]
        assert results[0]["agent"]["branch_id"] == branch.branch_id

        # 新分支没有可压缩的旧历史。工具声明超窗时不能删掉部分工具继续请求。
        other, fresh = rooms[1]
        scope = {**agent, "room_id": other.room_id, "branch_id": fresh.branch_id}
        initial = await call(_AGENT + "branch-configuration", scope)
        await call(
            _AGENT + "branch-configure",
            {
                **scope,
                "expected_head": initial["head_node_id"],
                "request_id": "narrow",
                "configuration": {
                    **initial["configuration"],
                    "model_options": {"context_window_tokens": 1024},
                },
            },
        )
        first = await call(_SEND, {**scope, "client_request_id": "narrow", "text": "检查"})
        await _wait_delivery(database, first["deliveries"][0]["delivery_id"], "failed")
        address = {"project_id": agent["project_id"], "room_id": other.room_id}
        (turn,) = (await call(_READ, address))["turns"]
        assert turn["error"] == "MODEL_CONTEXT_BUDGET_EXCEEDED"
        assert len(declarations) == 3
