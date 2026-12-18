from pathlib import Path

import pytest
from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from ghrah.agents.service.model_tool_wire import input_wire
from ghrah.chat.actor import ModelError
from ghrah.chat.store import open_store
from ghrah.communication.submission import Submission
from ghrah_core.actor import Message
from ghrah_core.project_runtime.endpoint_token_budget import EndpointTokenLimits
from ghrah_subject.agent_runtime.models import open_model
from ghrah_subject.agent_runtime.settings import ConfigurationError, load_settings, resolve_endpoint

AGENT = """[agent]
name = "测试 Agent"
system_prompt = "中文回答"

[model]
endpoint_name = "chat-main"
"""


def seed(database: Path, port: int, fmt: str = "openai.chat_completions"):
    with AgentsConfig(database) as config:
        config.create_provider("test-provider", "openai", f"http://127.0.0.1:{port}/v1")
        config.create_model_endpoint("test-provider", "chat-main", "test-model", fmt)


def test_resolves_default_agentconf_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    database = tmp_path / ".agentconf/config.db"
    database.parent.mkdir()
    seed(database, 9)
    source = tmp_path / "agent.toml"
    source.write_text(AGENT, encoding="utf-8")
    before = database.read_bytes()
    assert resolve_endpoint(load_settings(source)).model.model_name == "test-model"
    assert database.read_bytes() == before
    source.with_name("agent.local.toml").write_text('[model]\nendpoint_name = "missing"\n')
    with pytest.raises(ConfigurationError, match="端点无法解析"):
        resolve_endpoint(load_settings(source))


@pytest.mark.parametrize(
    ("fmt", "path", "response"),
    [
        (
            "openai.chat_completions",
            "chat/completions",
            {"choices": [{"message": {"content": "答"}}]},
        ),
        (
            "openai.responses",
            "responses",
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "答"}]}]},
        ),
        ("anthropic.messages", "messages", {"content": [{"type": "text", "text": "答"}]}),
    ],
)
async def test_local_endpoint_selected_by_component_uses_http(tmp_path, fmt, path, response):
    async def infer(request):
        data = await request.json()
        assert data["model"] == "test-model"
        dialogue = data.get("messages", data.get("input"))
        assert dialogue[-1] == {"role": "user", "content": "问"}
        return web.json_response(response)

    app = web.Application()
    app.router.add_post(f"/v1/{path}", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        seed(tmp_path / "user.db", runner.addresses[0][1], fmt)
        source = tmp_path / "agent.toml"
        source.write_text(AGENT, encoding="utf-8")
        source.with_name("agent.local.toml").write_text('[model]\nagentconf_db_path = "user.db"\n')
        async with open_model(load_settings(source), {}) as model:
            assert (
                await model.generate((Message("system", "中文回答"), Message("user", "问"))) == "答"
            )
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("window", [2048, 128000])
async def test_fixed_text_agent_keeps_complete_turns_within_endpoint_budget(tmp_path, window):
    requests = []

    async def infer(request):
        requests.append(await request.json())
        return web.json_response({"choices": [{"message": {"content": "答"}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        db = tmp_path / "user.db"
        seed(db, runner.addresses[0][1])
        with AgentsConfig(db) as config:
            profile = config.catalog_create(
                CapabilityProfile(
                    model_key="local/text",
                    display_name="固定文本预算",
                    max_context_length=window,
                    max_output_length=512,
                )
            )
            endpoint = config.get_model_endpoint("chat-main")
            config.update_model_endpoint(
                endpoint.name,
                expected_revision=endpoint.revision,
                capabilities_key=profile.model_key,
            )
        source = tmp_path / "agent.toml"
        source.write_text(AGENT)
        source.with_name("agent.local.toml").write_text('[model]\nagentconf_db_path = "user.db"\n')
        with open_store(tmp_path / "chat.db") as store:
            for index in range(19):
                item = store.accept(Submission(str(index), f"U{index:02}" + "汉" * 50))
                store.claim()
                store.settle(item.turn_id, reply=f"A{index:02}")
            history = store.context(20)
        assert len(history) == 38
        system, current = Message("system", "系统"), Message("user", "下一轮")
        async with open_model(load_settings(source), {}) as model:
            await model.generate((system, *history, current))
            if window == 2048:
                with pytest.raises(ModelError, match="MODEL_CONTEXT_BUDGET_EXCEEDED"):
                    await model.generate((system, Message("user", "X" * window)))
        (request,) = requests
        assert request["max_completion_tokens"] == 512
        limits = EndpointTokenLimits(window, 512)
        for count in range(19, -1, -1):
            selected = (system, *history[len(history) - 2 * count :], current)
            if limits.measure(
                {"messages": [input_wire(m) for m in selected]}, None
            ).fits_model_context:
                break
        assert count == 19 if window == 128000 else 0 < count < 16
        assert request["messages"] == [{"role": m.role, "content": m.text} for m in selected]
    finally:
        await runner.cleanup()
