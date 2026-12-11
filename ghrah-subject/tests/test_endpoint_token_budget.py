from types import SimpleNamespace

from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from ghrah_core.project_runtime.endpoint_token_budget import EndpointTokenLimits
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_state

_AGENT = "project/project-agent-"


def test_output_budget_honors_declared_capacity_and_explicit_override():
    def endpoint(window, cap, *, stale=False):
        return SimpleNamespace(
            capabilities=SimpleNamespace(max_context_length=window, max_output_length=cap),
            capability_sources={"max_context_length": "catalog", "max_output_length": "catalog"},
            metadata=SimpleNamespace(stale=stale),
            connection=SimpleNamespace(api_format="openai.chat_completions"),
        )

    limits = EndpointTokenLimits.resolve
    assert limits(endpoint(32_768, 8_192)) == EndpointTokenLimits(32_768, 8_192)
    assert limits(endpoint(16_384, 8_192)) == EndpointTokenLimits(16_384, 4_096)
    standard = endpoint(16_384, 8_192)
    assert limits(standard, output_override=6_000) == EndpointTokenLimits(16_384, 6_000)
    assert limits(standard, output_override=9_000) == EndpointTokenLimits(16_384, 8_192)
    assert limits(endpoint(4096, 8192), output_override=8192) == EndpointTokenLimits(4096, 4095)
    assert limits(endpoint(32_768, None)) == EndpointTokenLimits(32_768, 2_048)
    assert limits(endpoint(None, 8_192)) == EndpointTokenLimits(None, 8_192)
    assert limits(endpoint(32_768, 8_192, stale=True)) is None
    assert EndpointTokenLimits.from_wire(EndpointTokenLimits(None, 8192).wire()) == (
        EndpointTokenLimits(None, 8192)
    )


def test_budget_estimates_model_visible_input_and_skips_unknown_attachment_tokens():
    limits = EndpointTokenLimits(4096, 512)
    request = {"messages": [{"role": "user", "text": "中文"}]}
    base = limits.measure(request, 56 * 1024)
    with_tools = limits.measure(
        {**request, "tools": [{"name": "考察", "parameters": {"type": "object"}}]}, 56 * 1024
    )
    assert with_tools.estimated_input_tokens > base.estimated_input_tokens
    assert base.context_window_tokens == 4096 and base.reserved_output_tokens == 512
    assert base.fits_model_context
    attachment = limits.measure({**request, "attachment_token": "lease"}, 56 * 1024)
    assert attachment.estimated_input_tokens is None
    assert attachment.context_window_tokens == 4096 and attachment.fits_model_context is None
    assert EndpointTokenLimits.from_wire({"window": 2, "output": 3}) is None
    assert EndpointTokenLimits.from_wire(limits.wire()) == limits
    for provider, field in (
        ("openai.chat_completions", "max_completion_tokens"),
        ("openai.responses", "max_output_tokens"),
        ("anthropic.messages", "max_tokens"),
    ):
        body = {}
        limits.cap_response(provider, body)
        assert body == {field: 512}


async def test_declared_endpoint_window_is_enforced_before_the_http_dialogue(tmp_path):
    requests = []

    async def infer(request):
        requests.append(await request.json())
        return web.json_response({"choices": [{"message": {"content": "完成"}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        with AgentsConfig(tmp_path / "agentconf.db") as config:
            profile = config.catalog_create(
                CapabilityProfile(
                    model_key="local/small-window",
                    display_name="小窗口",
                    max_context_length=850,
                    max_output_length=70,
                )
            )
            config.create_model_endpoint(
                "test-provider",
                "small-window",
                "tiny",
                "openai.chat_completions",
                capabilities_key=profile.model_key,
            )
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, session), (other_room, _)) = await _create_agent(call, workspace)
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            scope["branch_id"] = branch["branch_id"]
            baseline = await call(_AGENT + "branch-configuration", scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "expected_head": baseline["head_node_id"],
                    "request_id": "small-window",
                    "configuration": {
                        **baseline["configuration"],
                        "model_endpoint": "small-window",
                    },
                },
            )
            await call(_AGENT + "start", agent)

            async def send(destination, key, text, state):
                receipt = await call(
                    "/api/project-room/messages",
                    {
                        **agent,
                        "room_id": destination.room_id,
                        "client_request_id": key,
                        "text": text,
                    },
                )
                (delivery,) = receipt["deliveries"]
                await _wait_state(database, delivery["turn_id"], state)
                return delivery["turn_id"]

            await send(room, "accepted", "中文", "completed")
            assert requests[0]["max_completion_tokens"] == 70
            too_long = await send(room, "hard-limit", "長" * 270, "failed")
            assert len(requests) == 1
            transcript = await call(
                "/api/project-room/transcript",
                {
                    "project_id": room.project_id,
                    "room_id": room.room_id,
                },
            )
            failed = next(turn for turn in transcript["turns"] if turn["turn_id"] == too_long)
            assert failed["error"] == "MODEL_CONTEXT_BUDGET_EXCEEDED"

            await send(other_room, "no-profile", "長" * 270, "completed")
            assert "max_completion_tokens" not in requests[1]
    finally:
        await runner.cleanup()
