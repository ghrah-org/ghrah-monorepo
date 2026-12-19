from types import SimpleNamespace

import pytest
from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from ghrah_core.project_runtime.endpoint_token_budget import EndpointTokenLimits
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery

_AGENT = "project/project-agent-"


def _endpoint(window, cap, *, api_format="openai.chat_completions", stale=False):
    return SimpleNamespace(
        capabilities=SimpleNamespace(max_context_length=window, max_output_length=cap),
        capability_sources={"max_context_length": "catalog", "max_output_length": "catalog"},
        metadata=SimpleNamespace(stale=stale),
        connection=SimpleNamespace(api_format=api_format),
    )


@pytest.mark.parametrize(
    ("window", "cap", "expected", "api_format"),
    [
        pytest.param(128_000, 16_384, 16_384, "openai.chat_completions", id="gpt-4o"),
        pytest.param(200_000, 64_000, 50_000, "anthropic.messages", id="claude-haiku-4-5"),
        pytest.param(400_000, 128_000, 100_000, "openai.responses", id="gpt-5.4-mini"),
        pytest.param(1_050_000, 128_000, 128_000, "openai.chat_completions", id="gpt-5.5"),
        pytest.param(1_048_576, 393_216, 262_144, "openai.responses", id="deepseek-v4.1-flash"),
    ],
)
def test_model_capacity_defaults_and_input_boundary(window, cap, expected, api_format):
    endpoint = _endpoint(window, cap, api_format=api_format)
    limits = EndpointTokenLimits.resolve(endpoint)
    responses = api_format == "openai.responses"
    assert limits == EndpointTokenLimits(window, expected, responses)
    assert EndpointTokenLimits.from_wire(limits.wire()) == limits
    assert EndpointTokenLimits.resolve(endpoint, output_override=cap) == EndpointTokenLimits(
        window, cap, responses
    )
    assert EndpointTokenLimits.resolve(endpoint, output_override=cap + 1) == EndpointTokenLimits(
        window, cap, responses
    )

    # 按本地 UTF-8 估算器构造恰好用尽输入余量的请求，包含消息封装开销。
    message = {"role": "user", "text": ""}
    request = {"messages": [message]}
    overhead = limits.measure(request, None).estimated_input_tokens
    message["text"] = "a" * (window - expected - overhead)
    assert limits.measure(request, None).fits_model_context is True
    message["text"] += "a"
    assert limits.measure(request, None).fits_model_context is False


def test_output_budget_with_missing_stale_or_inconsistent_capacity():
    limits = EndpointTokenLimits.resolve
    assert limits(_endpoint(4096, 8192), output_override=8192) == EndpointTokenLimits(4096, 4095)
    assert limits(_endpoint(400_000, None)) == EndpointTokenLimits(400_000, 2_048)
    assert limits(_endpoint(None, 128_000)) == EndpointTokenLimits(None, 128_000)
    assert limits(_endpoint(400_000, 128_000, stale=True)) is None
    assert EndpointTokenLimits.from_wire(EndpointTokenLimits(None, 128_000).wire()) == (
        EndpointTokenLimits(None, 128_000)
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
                return await _wait_delivery(database, delivery["delivery_id"], state)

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
