import asyncio
import os
import signal
import sqlite3
import sys
from contextlib import closing, suppress
from pathlib import Path

import pytest
from aiohttp import web
from ghrah.legacy.core import open_core
from ghrah_kernel.payloads import encode_payload
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="需要 Linux 共享映射和 procfs")


def _pool_reclaimed(pids: tuple[int, ...]) -> bool:
    for pid in pids:
        process = Path(f"/proc/{pid}")
        with suppress(FileNotFoundError, ProcessLookupError):
            if "memfd:ghrah-map" in (process / "maps").read_text():
                return False
            for fd in (process / "fd").iterdir():
                with suppress(FileNotFoundError, ProcessLookupError):
                    if "memfd:ghrah-map" in os.readlink(fd):
                        return False
    return True


async def _reclaimed(pids: tuple[int, ...]) -> None:
    async with asyncio.timeout(3):
        while not _pool_reclaimed(pids):
            await asyncio.sleep(0.02)


async def _terminal(database: Path, turn: str) -> tuple[str, str | None]:
    async with asyncio.timeout(8):
        with closing(sqlite3.connect(database, isolation_level=None, timeout=0.25)) as reader:
            while True:
                result = reader.execute(
                    "SELECT state, error FROM deliveries JOIN turns USING(delivery_id) "
                    "WHERE turn_id = ?",
                    (turn,),
                ).fetchone()
                if result is not None and result[0] in {"failed", "interrupted"}:
                    return result
                await asyncio.sleep(0.02)


async def test_project_model_mapping_dispatches_long_history_and_recovers_after_cancel_and_loss(
    tmp_path,
):
    prompts = [f"{index}:" + "输入" * 630 + f"-尾段{index}" for index in range(8)]
    responses = [f"回复{index}:" + "长" * 5300 + f"-结尾{index}" for index in range(8)]
    received = {}
    entered = {index: asyncio.Event() for index in (5, 6)}
    disconnected = {index: asyncio.Event() for index in entered}

    async def infer(request):
        payload = await request.json()
        messages = [message["content"] for message in payload["messages"]]
        index = int(messages[-1].split(":", 1)[0])
        received[index] = messages
        if index in entered:
            entered[index].set()
            try:
                await asyncio.Event().wait()
            finally:
                disconnected[index].set()
        return web.json_response({"choices": [{"message": {"content": responses[index]}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        database = tmp_path / "core/core.sqlite3"
        runtime = {}
        completed = []
        async with _edition(manifest, {}, runtime=runtime) as call:
            scope, ((room, _), _) = await _create_agent(call, None)
            worker = await call("project/project-agent-start", scope)
            pids = (
                runtime["kernel_pid"],
                runtime["services"]["core-abilities"]["pid"],
                worker["pid"],
            )
            assert len(set(pids)) == 3

            async def submit(index: int) -> str:
                result = await call(
                    "/api/project-room/messages",
                    {
                        **scope,
                        "room_id": room.room_id,
                        "client_request_id": f"long-{index}",
                        "text": prompts[index],
                    },
                )
                return await _wait_delivery(database, result["deliveries"][0]["delivery_id"])

            expected = ["采用项目模型"]
            for index in range(5):
                turn = await submit(index)
                completed.append(turn)
                await _wait_state(database, turn, "completed")
                assert received[index] == [*expected, prompts[index]]
                expected.extend((prompts[index], responses[index]))
            assert len(encode_payload(received[4])) > 65_536
            assert 15_000 < len(responses[4].encode()) <= 16_384
            transcript = await call(
                "/api/project-room/transcript",
                {"project_id": room.project_id, "room_id": room.room_id},
            )
            recent = next(item for item in transcript["turns"] if item["turn_id"] == completed[-1])
            assert recent["reply"]["text"] == responses[4]
            await _reclaimed(pids)

            aborted = await submit(5)
            await asyncio.wait_for(entered[5].wait(), 5)
            assert received[5] == [*expected, prompts[5]]
            active = (await call("project/project-agent-get", scope))["runtime"]["active_turns"]
            (target,) = [item for item in active if item["turn_id"] == aborted]
            keys = (
                "turn_id",
                "delivery_id",
                "branch_id",
                "generation",
                "instance_id",
            )
            await call(
                "project/project-agent-turn-abort",
                {**scope, **{key: target[key] for key in keys}, "request_id": "abort-mapped-input"},
            )
            assert await _terminal(database, aborted) == ("interrupted", "TURN_ABORTED")
            await asyncio.wait_for(disconnected[5].wait(), 5)
            await _reclaimed(pids)

            lost = await submit(6)
            await asyncio.wait_for(entered[6].wait(), 5)
            assert len(encode_payload(received[6])) > 65_536
            assert received[6][-1] == prompts[6]
            os.kill(worker["pid"], signal.SIGKILL)
            state, error = await _terminal(database, lost)
            assert (state, error) in {
                ("interrupted", "TURN_INTERRUPTED"),
                ("failed", "MODEL_UNAVAILABLE"),
            }
            await asyncio.wait_for(disconnected[6].wait(), 5)
            await _reclaimed(pids)

            async with asyncio.timeout(8):
                while True:
                    status = (await call("project/project-agent-get", scope))["runtime"]
                    if status["pid"] != worker["pid"] and status["phase"] in {
                        "ready",
                        "failed",
                        "disabled",
                    }:
                        break
                    await asyncio.sleep(0.02)
            replacement = await call("project/project-agent-start", scope)
            assert replacement["phase"] == "ready"
            assert replacement["instance_id"] != worker["instance_id"]
            recovered = await submit(7)
            await _wait_state(database, recovered, "completed")
            assert len(encode_payload(received[7])) > 65_536
            assert received[7][-1] == prompts[7]
            await _reclaimed((*pids[:2], replacement["pid"]))

        with open_core(database) as core:
            assert [
                core.messages.turn(scope["agent_id"], turn).reply.text for turn in completed
            ] == (responses[:5])
            assert core.messages.turn(scope["agent_id"], aborted).reply is None
            assert core.messages.turn(scope["agent_id"], lost).reply is None
            assert core.messages.turn(scope["agent_id"], recovered).reply.text == responses[7]
    finally:
        await runner.cleanup()


async def test_large_mixed_reply_and_room_detail_survive_control_frame_budget(tmp_path):
    import base64
    import json

    visible, final = "继续核对" * 6500, "核对完成" * 7500
    tool_ids = ["one", "two", "three"]
    calls = [
        {
            "id": call_id,
            "type": "function",
            "function": {"name": "branch_info", "arguments": "{}"},
        }
        for call_id in tool_ids
    ]
    seen = []

    async def infer(request):
        messages = (await request.json())["messages"]
        tools = [entry for entry in messages if entry["role"] == "tool"]
        if not tools:
            seen.append("first")
            message = {"content": visible, "tool_calls": calls}
        else:
            seen.append("followup")
            assert [entry["tool_call_id"] for entry in tools] == tool_ids
            assistant = next(entry for entry in messages if entry.get("tool_calls"))
            assert assistant["content"] == visible
            message = {"content": final}
        return web.json_response({"choices": [{"message": message}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        async with _edition(manifest, {}) as call:
            scope, ((room, _), (other_room, _)) = await _create_agent(call, None)
            ref = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
            await call("project/project-agent-ability-grant", {**scope, "ref": ref})
            await call(
                "project/project-agent-ability-bind", {**scope, "ref": ref, "name": "branch_info"}
            )
            await call("project/project-agent-start", scope)
            address = {"project_id": room.project_id, "room_id": room.room_id}
            submitted = await call(
                "/api/project-room/messages",
                {
                    **address,
                    "agent_id": scope["agent_id"],
                    "client_request_id": "large",
                    "text": "混合",
                },
            )
            turn = await _wait_delivery(
                tmp_path / "core/core.sqlite3", submitted["deliveries"][0]["delivery_id"]
            )
            await _wait_state(tmp_path / "core/core.sqlite3", turn, "completed")
            route = "/api/project-room/transcript"
            summary = (await call(route, address))["turns"][0]
            assert summary["turn_id"] == turn and summary["detail_pending"]
            address_detail = {"turn_id": turn, "agent_id": scope["agent_id"], "offset": 1}
            await call(
                route,
                {**address, "detail": {**address_detail, "version": "old"}},
                expected_error="STALE_REFERENCE",
            )
            await call(
                route,
                {
                    **address,
                    "room_id": other_room.room_id,
                    "detail": {**address_detail, "offset": 0},
                },
                expected_error="NOT_FOUND",
            )
            payload = bytearray()
            version, offset = None, 0
            pages = 0
            while offset is not None:
                page = await call(
                    route,
                    {
                        **address,
                        "detail": {
                            "turn_id": turn,
                            "agent_id": scope["agent_id"],
                            "version": version,
                            "offset": offset,
                        },
                    },
                )
                assert page["version"] == (version or page["version"])
                version, offset = page["version"], page["next_offset"]
                payload.extend(base64.b64decode(page["data"]))
                pages += 1
            detail = json.loads(payload)
            assert detail["reply"]["text"] == final
            assert [item["call_id"] for item in detail["tool_calls"]] == tool_ids
            assert pages > 1
            assert seen == ["first", "followup"]
    finally:
        await runner.cleanup()
