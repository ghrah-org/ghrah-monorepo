import json
import sqlite3
import sys
from base64 import b64decode
from contextlib import asynccontextmanager, closing

import pytest
from aiohttp import web
from ghrah_subject.storage import open_database
from project_execution_fixture import model_edition
from template_fixture import TemplateFixture
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _READ_REF, _function, _reply

_AGENT = "project/project-agent-"
_SEND = "/api/project-room/messages"
_READ = "/api/project-room/transcript"


def test_template_retains_all_distinct_members(tmp_path):
    members = [
        {
            "namespace": "example",
            "name": "group",
            "member": f"example.group.op_{i:02d}",
            "version": "1.0",
            "type": "operation",
            "ability_type": "external",
        }
        for i in range(65)
    ]
    with open_database(tmp_path / "subject.db") as db:
        template = TemplateFixture(db).create(
            "observer",
            request_id="all",
            config={
                "metadata": {"namespace": "example", "name": "group"},
                "available_members": members,
            },
        )
        assert template.value["available_members"] == members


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


async def test_room_long_text_and_blocks_round_trip_without_duplicate_delivery(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "0")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "1")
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
        await call(_AGENT + "ability-unbind", {**agent, "name": _READ_REF["member"]})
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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
async def test_large_room_request_reaches_core_once(tmp_path, monkeypatch):
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    monkeypatch.setenv("GHRAH_MAPPING_WINDOW_BYTES", "8192")
    monkeypatch.setenv("GHRAH_MAPPING_OBJECTS", "1")
    prompts = []

    async def model(request):
        prompts.append((await request.json())["messages"][-1]["content"])
        return _reply(text="收到")

    async with _project(tmp_path, model) as (call, agent, rooms, database):
        room, branch = rooms[0]
        address = {"project_id": room.project_id, "room_id": room.room_id}
        args = {**agent, **address, "branch_id": branch.branch_id, "client_request_id": "large"}
        text = "x" * 70000
        await call(_SEND, {**args, "text": "a" * 400000}, expected_error="INVALID_ARGUMENT")
        denied = await call(
            _SEND,
            {**args, "blocks": [{"type": "text", "text": "y" * 8000}] * 9},
            expected_error="INVALID_ARGUMENT",
        )
        assert denied["effect"] == "PROVIDER_REPORTED_NO_EFFECT"
        first = await call(_SEND, {**args, "text": text})
        assert first["created"]
        delivery = first["deliveries"][0]["delivery_id"]
        turn = await _wait_delivery(database, delivery)
        await _wait_state(database, turn, "completed")
        repeated = await call(_SEND, {**args, "text": text})
        assert not repeated["created"] and repeated["message_id"] == first["message_id"]
        assert repeated["deliveries"][0]["delivery_id"] == delivery
        await call(_SEND, {**args, "text": text + "!"}, expected_error="IDEMPOTENCY_CONFLICT")
        assert prompts == [text]
        with closing(sqlite3.connect(database)) as db:
            rows = db.execute(
                "SELECT message_id, delivery_id, text FROM messages "
                "JOIN deliveries USING(message_id) WHERE client_request_id='large'"
            ).fetchall()
            assert rows == [(first["message_id"], delivery, text)]
        (item,) = (await call(_READ, address))["turns"]
        assert item["detail_pending"]
        detail = {"agent_id": agent["agent_id"], "delivery_id": delivery, "offset": 0}
        payload = bytearray()
        while True:
            chunk = await call(_READ, {**address, "detail": detail})
            payload.extend(b64decode(chunk["data"]))
            if chunk["next_offset"] is None:
                break
            detail.update(offset=chunk["next_offset"], version=chunk["version"])
        assert json.loads(payload)["text"] == text


@pytest.mark.skipif(sys.platform != "linux", reason="Linux memfd")
async def test_inner_request_quota_releases_unused_room_turn(tmp_path, monkeypatch):
    from ghrah_kernel.payloads import encode_payload

    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", "0")
    quota = 71000
    monkeypatch.setenv("GHRAH_MAPPING_SNAPSHOT_BYTES", str(quota))
    prompts = []

    async def model(request):
        prompts.append((await request.json())["messages"][-1]["content"])
        return _reply(text="已收到")

    async with _project(tmp_path, model) as (call, agent, rooms, database):
        room, branch = rooms[0]
        args = {
            **agent,
            "room_id": room.room_id,
            "branch_id": branch.branch_id,
            "client_request_id": "inner-quota",
            "text": "",
        }
        args["text"] = "x" * (quota - len(encode_payload(args)))
        assert len(encode_payload(args)) == quota
        outer = await call(
            _SEND, {**args, "text": args["text"] + "x"}, expected_error="MAPPING_QUOTA_EXCEEDED"
        )
        assert outer["effect"] == "NOT_DISPATCHED"
        inner = await call(_SEND, args, expected_error="MAPPING_QUOTA_EXCEEDED")
        assert inner["effect"] == "PROVIDER_REPORTED_NO_EFFECT"
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT count(*) FROM messages WHERE client_request_id='inner-quota'"
            ).fetchone() == (0,)
        room, branch = rooms[1]
        retry = await call(
            _SEND,
            {**args, "room_id": room.room_id, "branch_id": branch.branch_id, "text": "小请求"},
        )
        turn = await _wait_delivery(database, retry["deliveries"][0]["delivery_id"])
        await _wait_state(database, turn, "completed")
        assert prompts == ["小请求"]
