import asyncio
import sqlite3
from contextlib import closing
from os import getenv

from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state


async def test_room_model_step_uses_branch_timeout_and_output_budget(tmp_path):
    cross_old_deadlines = getenv("GHRAH_TEST_LONG_MODEL_STEP") == "1"
    long_delay, long_timeout = (66.25, 75) if cross_old_deadlines else (1.2, 4)
    entered = {prompt: asyncio.Event() for prompt in ("短限", "端点短限", "取消")}
    disconnected = {prompt: asyncio.Event() for prompt in entered}
    output_limits = {}
    long_reply = "完整模型回复" * 4_000

    async def infer(request):
        body = await request.json()
        prompt = body["messages"][-1]["content"]
        output_limits[prompt] = body.get("max_completion_tokens")
        if prompt in entered:
            entered[prompt].set()
        try:
            if prompt == "短限":
                await asyncio.sleep(1.2)
            if prompt in {"端点短限", "取消"}:
                await asyncio.Event().wait()
            if prompt == "长限":
                await asyncio.sleep(long_delay)
                enough = (output_limits[prompt] or 0) >= 128_000
                return web.json_response(
                    {
                        "choices": [
                            {
                                "finish_reason": "stop" if enough else "length",
                                "message": {"content": long_reply if enough else "截断"},
                            }
                        ]
                    }
                )
            return web.json_response({"choices": [{"message": {"content": "收到"}}]})
        except asyncio.CancelledError:
            if prompt in disconnected:
                disconnected[prompt].set()
            raise

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        manifest = model_edition(tmp_path, port)
        with AgentsConfig(tmp_path / "agentconf.db") as config:
            profile = config.catalog_create(
                CapabilityProfile(
                    model_key="local/long-output",
                    display_name="GPT-5.5 容量的本机端点",
                    max_context_length=1_050_000,
                    max_output_length=128_000,
                )
            )
            config.create_provider(
                "short-http",
                "openai",
                f"http://127.0.0.1:{port}/v1",
                connection_options={"timeout": 0.25},
            )
            endpoints = (("test-provider", "long-output"), ("short-http", "short-http"))
            for provider, endpoint in endpoints:
                config.create_model_endpoint(
                    provider,
                    endpoint,
                    endpoint,
                    "openai.chat_completions",
                    capabilities_key=profile.model_key,
                )
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, branch), _) = await _create_agent(call, None)
            address = {"project_id": room.project_id, "room_id": room.room_id}
            scope = {**agent, **address, "branch_id": branch.branch_id}
            agent_route = "project/project-agent-"

            async def configure(key, seconds, endpoint="long-output", *, max_output=None):
                baseline = await call(agent_route + "branch-configuration", scope)
                options = {} if max_output is None else {"max_output_tokens": max_output}
                await call(
                    agent_route + "branch-configure",
                    {
                        **scope,
                        "request_id": key,
                        "expected_head": baseline["head_node_id"],
                        "configuration": {
                            **baseline["configuration"],
                            "model_endpoint": endpoint,
                            "communication_timeout": seconds,
                            "model_options": options,
                        },
                    },
                )

            async def send(key, prompt):
                receipt = await call(
                    "/api/project-room/messages",
                    {**agent, **address, "client_request_id": key, "text": prompt},
                )
                (delivery,) = receipt["deliveries"]
                return await _wait_delivery(database, delivery["delivery_id"])

            def turn(turn_id):
                with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
                    reader.row_factory = sqlite3.Row
                    return reader.execute(
                        """SELECT d.state, d.error, r.text AS reply
                           FROM deliveries d JOIN turns t USING(delivery_id)
                           LEFT JOIN messages r ON r.message_id = d.reply_message_id
                           WHERE t.turn_id = ?""",
                        (turn_id,),
                    ).fetchone()

            await configure("short-limit", 0.7)
            worker = await call(agent_route + "start", agent)
            short = await send("short", "短限")
            await asyncio.wait_for(entered["短限"].wait(), 5)
            await _wait_state(database, short, "failed")
            await asyncio.wait_for(disconnected["短限"].wait(), 5)
            assert turn(short)["error"] == "MODEL_TIMEOUT"

            await configure("long-limit", long_timeout)
            long = await send("long", "长限")
            async with asyncio.timeout(long_timeout + 5):
                while (record := turn(long))["state"] not in {"completed", "failed", "interrupted"}:
                    await asyncio.sleep(0.025)
            assert record["state"] == "completed", record["error"]
            assert output_limits["长限"] == 128_000
            assert record["reply"] == long_reply

            await configure("short-http", 4, "short-http", max_output=64_000)
            endpoint_timeout = await send("endpoint-timeout", "端点短限")
            await asyncio.wait_for(entered["端点短限"].wait(), 5)
            await _wait_state(database, endpoint_timeout, "failed")
            await asyncio.wait_for(disconnected["端点短限"].wait(), 5)
            assert turn(endpoint_timeout)["error"] == "MODEL_TIMEOUT"
            assert output_limits["端点短限"] == 64_000

            await configure("no-deadline", -1)
            cancelled = await send("cancelled", "取消")
            await asyncio.wait_for(entered["取消"].wait(), 5)
            active = (await call(agent_route + "get", agent))["runtime"]["active_turns"]
            (target,) = [item for item in active if item["turn_id"] == cancelled]
            assert target["room_id"] == room.room_id
            keys = ("turn_id", "delivery_id", "branch_id", "room_id", "generation", "instance_id")
            await call(
                agent_route + "turn-abort",
                {**agent, **{key: target[key] for key in keys}, "request_id": "abort-model"},
            )
            await _wait_state(database, cancelled, "interrupted")
            await asyncio.wait_for(disconnected["取消"].wait(), 5)
            record = turn(cancelled)
            assert record["error"] == "TURN_ABORTED" and record["reply"] is None

            recovered = await send("recovered", "恢复")
            await _wait_state(database, recovered, "completed")
            assert turn(recovered)["reply"] == "收到"
            assert (await call(agent_route + "get", agent))["runtime"]["pid"] == worker["pid"]
    finally:
        await runner.cleanup()
