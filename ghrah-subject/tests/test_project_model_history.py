"""从受管 Room 的真实 HTTP 请求核对模型原文与摘要覆盖。"""

import json
import sqlite3
from contextlib import closing

import pytest
from aiohttp import web
from project_execution_fixture import model_edition
from test_large_context_backpressure import _register_model
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state

_AGENT = "project/project-agent-"


@pytest.mark.parametrize(
    "scenario",
    ["narrow", "wide", "narrowed", "summary-failure"],
)
async def test_model_budget_decides_whether_to_retain_or_compact_history(tmp_path, scenario):
    window = 8192 if scenario == "narrow" else 4_194_304
    switch = scenario in {"narrowed", "summary-failure"}
    dialogues = []
    summaries = []
    summary = "保留第一轮的决定"

    async def infer(request):
        body = await request.json()
        assert body["max_output_tokens"] == window // 4
        messages = [(m["role"], m["content"]) for m in body["input"]]
        if body.get("instructions", "").startswith("压缩以下已完成的对话"):
            summaries.append(json.loads(messages[-1][1]))
            if scenario == "summary-failure" and len(summaries) > 1:
                return web.json_response({"error": {"message": "摘要服务失败"}}, status=500)
            reply = summary
        else:
            dialogues.append(messages)
            reply = f"A{len(dialogues):02}" + ("a" * 850 if switch else "")
        return web.json_response(
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": reply}]}]}
        )

    app = web.Application()
    app.router.add_post("/v1/responses", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        _register_model(tmp_path / "agentconf.db", "history-model", window)
        async with _edition(manifest, {}) as call:
            agent, ((room, branch), _) = await _create_agent(call, None)
            scope = {**agent, "room_id": room.room_id, "branch_id": branch.branch_id}

            async def configure(size):
                snapshot = await call(_AGENT + "branch-configuration", scope)
                await call(
                    _AGENT + "branch-configure",
                    {
                        **scope,
                        "request_id": f"window-{size}",
                        "expected_head": snapshot["head_node_id"],
                        "configuration": {
                            **snapshot["configuration"],
                            "model_endpoint": "history-model",
                            "model_options": {
                                "context_window_tokens": size,
                                "max_output_tokens": size // 4,
                            },
                        },
                    },
                )

            await configure(window)
            await call(_AGENT + "start", agent)
            history = []
            turns = []
            covered = 0
            database = tmp_path / "core/core.sqlite3"
            for index in range(1, 21):
                if switch and index == 18:
                    window = 8192
                    await configure(window)
                previous_batches = len(summaries)
                prompt = "X" * 3900 if index == 18 and not switch else f"U{index:02}"
                receipt = await call(
                    "/api/project-room/messages",
                    {**scope, "client_request_id": str(index), "text": prompt},
                )
                turn = await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])
                turns.append(turn)
                if scenario == "summary-failure" and index == 18:
                    await _wait_state(database, turn, "failed")
                    status = await call(_AGENT + "branch-compaction-status", scope)
                    assert status["summary"] is None and status["automatic"]["state"] == "failed"
                    assert len(dialogues) == 17 and len(summaries) >= 2
                    assert summaries[1]["previous_summary"] == summary
                    return
                await _wait_state(database, turn, "completed")
                if index <= 17 or window > 8192:
                    assert not summaries
                for batch in summaries[previous_batches:]:
                    prior_summary = history[0] == ("user", "此前对话摘要：\n" + summary)
                    assert batch["previous_summary"] == (summary if prior_summary else "")
                    start = int(prior_summary)
                    count = len(batch["turns"])
                    covered += count
                    assert count and len(history) - start - count * 2 >= 8
                    expected = [
                        (role, t[key])
                        for t in batch["turns"]
                        for role, key in (("user", "input"), ("assistant", "reply"))
                    ]
                    assert history[start : start + count * 2] == expected
                    history[: start + count * 2] = [("user", "此前对话摘要：\n" + summary)]
                if window == 8192 and index == 18:
                    if switch:
                        assert len(summaries) >= 2
                    else:
                        assert len(summaries) == 1 and len(summaries[0]["turns"]) == 8
                    status = await call(_AGENT + "branch-compaction-status", scope)
                    assert status["automatic"] == {
                        "turn_id": turn,
                        "state": "compacted",
                        "reason": None,
                    }
                    with closing(sqlite3.connect(database)) as db:
                        (sequence,) = db.execute(
                            "SELECT sequence FROM turns JOIN deliveries USING(delivery_id) "
                            "WHERE turn_id = ?",
                            (turns[covered - 1],),
                        ).fetchone()
                    assert int(status["summary"]["through_sequence"]) == sequence
                assert dialogues[-1] == [*history, ("user", prompt)]
                history.extend(
                    (
                        ("user", prompt),
                        ("assistant", f"A{index:02}" + ("a" * 850 if switch else "")),
                    )
                )
            assert len(dialogues) == 20
    finally:
        await runner.cleanup()
