import asyncio

from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery

_AGENT = "project/project-agent-"
_COMPACT = _AGENT + "branch-compact"
_STATUS = _AGENT + "branch-compaction-status"
_SUMMARY = "旧史摘要"


async def test_branch_compaction_shares_agent_slots_and_pins_fork_visibility(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()
    model_inputs = {}

    async def infer(request):
        messages = [row["content"] for row in (await request.json())["messages"]]
        if messages[0].startswith("压缩以下已完成的对话"):
            model_inputs["compaction"] = messages[-1]
            entered.set()
            await release.wait()
            output = _SUMMARY
        else:
            model_inputs[messages[-1]] = messages
            output = f"答复 {messages[-1]}"
        return web.json_response({"choices": [{"message": {"content": output}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1], slots=2)
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, session), _) = await _create_agent(call, workspace)
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            await call(_AGENT + "start", agent)

            async def send(text, request, branch_id=None):
                result = await call(
                    "/api/project-room/messages",
                    {
                        **agent,
                        "room_id": room.room_id,
                        "text": text,
                        "client_request_id": request,
                        **({"branch_id": branch_id} if branch_id else {}),
                    },
                )
                return result["deliveries"][0]["delivery_id"]

            old_texts = [f"历史 {index} " + "内容" * 14 for index in range(5)]
            for index, text in enumerate(old_texts):
                await _wait_delivery(database, await send(text, f"history-{index}"), "completed")
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            target = {**scope, "branch_id": branch["branch_id"]}
            expected = branch["head_node_id"]
            old_fork = await call(
                _AGENT + "chain-fork",
                {**target, "node_id": expected, "name": "原分支", "request_id": "old-fork"},
            )
            receipt = {**target, "expected_head": expected, "request_id": "compress"}
            assert (await call(_COMPACT, receipt))["state"] == "queued"
            await asyncio.wait_for(entered.wait(), 5)
            status = await call(_STATUS, target)
            assert status["request"]["state"] == "running" and status["summary"] is None
            assert (await call(_AGENT + "get", agent))["runtime"]["occupied_slots"] == 1
            assert old_texts[0] in model_inputs["compaction"]
            assert old_texts[1] not in model_inputs["compaction"]

            old_config = await call(_AGENT + "branch-configuration", target)
            await call(
                _AGENT + "branch-configure",
                {
                    **target,
                    "expected_head": expected,
                    "request_id": "configure-during",
                    "configuration": {**old_config["configuration"], "system_prompt": "修改提示词"},
                },
                expected_error="CONTEXT_BUSY",
            )
            delayed = await send("同分支新消息", "on-held-branch")
            peer = await send("旧派生消息", "on-peer-branch", old_fork["branch_id"])
            await _wait_delivery(database, peer, "completed")
            await _wait_delivery(database, delayed, "pending")
            assert old_texts[0] in model_inputs["旧派生消息"]
            assert not any(_SUMMARY in text for text in model_inputs["旧派生消息"])
            assert "同分支新消息" not in model_inputs
            second = await call(_COMPACT, {**receipt, "request_id": "second"})
            assert second["state"] == "queued"

            release.set()
            await _wait_delivery(database, delayed, "completed")
            completed = await call(_STATUS, {**target, "request_id": "compress"})
            record, summary = completed["request"], completed["summary"]
            assert record["state"] == "done" and record["outcome"] == "compacted"
            assert summary["endpoint_revision"] and summary["node_id"] == record["summary_node_id"]
            assert "此前对话摘要：\n" + _SUMMARY in model_inputs["同分支新消息"]
            assert old_texts[0] not in model_inputs["同分支新消息"]
            assert all(text in model_inputs["同分支新消息"] for text in old_texts[1:])
            async with asyncio.timeout(5):
                while (failed := (await call(_STATUS, target))["request"])["state"] != "failed":
                    await asyncio.sleep(0.02)
            assert failed["error"] == "BRANCH_HEAD_CONFLICT"
            assert not (await call(_COMPACT, receipt))["changed"]

            inherited = await call(
                _AGENT + "chain-fork",
                {
                    **target,
                    "node_id": summary["node_id"],
                    "name": "采用摘要后",
                    "request_id": "new-fork",
                },
            )
            inherited_status = await call(_STATUS, {**scope, "branch_id": inherited["branch_id"]})
            assert inherited_status["request"] is None and inherited_status["summary"] == summary
            before_status = await call(_STATUS, {**scope, "branch_id": old_fork["branch_id"]})
            assert before_status["summary"] is None
    finally:
        release.set()
        await runner.cleanup()
