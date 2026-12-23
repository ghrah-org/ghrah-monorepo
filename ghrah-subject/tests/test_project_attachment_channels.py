"""用真实 Subject、Core、模型 Worker 和内核验证双段附件通道。"""

import asyncio
import json
import os
import shutil
import signal
import sys
from collections import Counter
from pathlib import Path

import pytest
from aiohttp import FormData, web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="描述符交接依赖 Linux")


async def _until(trace, predicate):
    async with asyncio.timeout(10):
        while True:
            rows = [json.loads(line) for line in trace.read_text().splitlines() if line]
            if predicate(rows):
                return rows
            await asyncio.sleep(0.025)


def _two_live_channels(rows):
    return (
        len([row for row in rows if row["event"] == "channel"]) == 2
        and len([row for row in rows if row["event"] == "endpoint"]) == 4
        and any(row["event"] == "gated" for row in rows)
        and any(row["event"] == "wrote" and row["role"] == "core" for row in rows)
        and not any(row["event"] == "channel_closed" for row in rows)
    )


async def _assert_reclaimed(trace):
    def reclaimed(rows):
        sources = {row["source"] for row in rows if row["event"] == "channel"}
        if len(sources) != 2 or sources != {
            row["reference"] for row in rows if row["event"] == "source_closed"
        }:
            return False
        closed = {row["reference"] for row in rows if row["event"] == "fd_closed" and row["closed"]}
        acquired = [row for row in rows if row["event"] == "endpoint"]
        return (
            len({row["channel"] for row in rows if row["event"] == "object_released"}) == 2
            and len(acquired) == 4
            and all(
                row["reference"] in closed or not Path(f"/proc/{row['pid']}/fd").exists()
                for row in acquired
            )
        )

    rows = await _until(trace, reclaimed)
    channels = {row["channel"]: row for row in rows if row["event"] == "channel"}
    assert {row["action"] for row in channels.values()} == {
        "room_attachment_read",
        "room_model_attachment",
    }
    assert {
        row["channel"] for row in rows if row["event"] == "channel_closed" and row["closed"]
    } == set(channels)
    assert len({row["pid"] for row in rows if row["event"] == "endpoint"}) == 3
    by_role = {row["reference"]: row["role"] for row in rows if row["event"] == "endpoint"}
    assert {
        (row["action"], by_role[row["writer"]], by_role[row["reader"]]) for row in channels.values()
    } == {
        ("room_attachment_read", "subject", "core"),
        ("room_model_attachment", "core", "worker"),
    }
    return rows


@pytest.mark.parametrize("ending", ["completed", "cancel", "subject", "core", "worker"])
async def test_attachment_channel_chain_reclaims_both_hops(tmp_path, monkeypatch, ending):
    proof = tmp_path / "probe"
    proof.mkdir()
    shutil.copyfile(
        Path(__file__).with_name("attachment_channel_probe.py"), proof / "sitecustomize.py"
    )
    trace = proof / "trace.jsonl"
    trace.touch()
    monkeypatch.setenv("ROOM_CHANNEL_TRACE", str(trace))
    monkeypatch.setenv("ROOM_CHANNEL_PAUSE", "0" if ending == "completed" else "1")
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(
            filter(
                None,
                (
                    str(proof),
                    os.environ.get("PYTHONPATH"),
                ),
            )
        ),
    )
    content = "附件正文\n" + "xyz" * 20000
    prompts = []

    async def infer(request):
        prompts.append((await request.json())["messages"][-1]["content"])
        return web.json_response({"choices": [{"message": {"content": "已读附件"}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        edition = model_edition(tmp_path, runner.addresses[0][1])
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        async with _edition(edition, {}) as call:
            agent, ((room, _), _) = await _create_agent(call, workspace)
            await call("project/project-agent-start", agent)
            scope = {"project_id": room.project_id, "room_id": room.room_id}
            reserved = await call("/api/project-room/attachment-reserve", scope)
            body = FormData()
            body.add_field("file", content.encode(), filename="notes.txt")
            stored = await call(
                f"/api/project-room/attachment-upload?upload_token={reserved['upload_token']}",
                form=body,
            )
            receipt = await call(
                "/api/project-room/messages",
                {
                    **agent,
                    **scope,
                    "client_request_id": "attachment",
                    "blocks": [{"type": "file", "attachment_id": stored["attachment_id"]}],
                },
            )
            database = tmp_path / "core/core.sqlite3"
            turn_id = await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])
            if ending == "completed":
                await _wait_state(database, turn_id, "completed")
            else:
                rows = await _until(trace, _two_live_channels)
                if ending == "cancel":
                    transcript = await call("/api/project-room/transcript", scope)
                    turn = next(item for item in transcript["turns"] if item["turn_id"] == turn_id)
                    aborted = await call(
                        "project/project-agent-turn-abort",
                        {
                            **agent,
                            "request_id": "abort",
                            "room_id": room.room_id,
                            **{
                                key: turn[key]
                                for key in (
                                    "turn_id",
                                    "delivery_id",
                                    "branch_id",
                                    "generation",
                                    "instance_id",
                                )
                            },
                        },
                    )
                    assert aborted["error"] == "TURN_ABORTED"
                else:
                    pid = next(row["pid"] for row in rows if row.get("role") == ending)
                    os.kill(pid, signal.SIGKILL)
            final = await _assert_reclaimed(trace)
            if ending == "completed":
                sent = Counter()
                for row in final:
                    if row["event"] == "wrote":
                        sent[row["role"]] += row["size"]
                assert sent == {"subject": len(content.encode()), "core": len(content.encode())}
                assert prompts == [[{"type": "text", "text": f"附件 notes.txt\n{content}"}]]
            else:
                assert not prompts
    finally:
        await runner.cleanup()
