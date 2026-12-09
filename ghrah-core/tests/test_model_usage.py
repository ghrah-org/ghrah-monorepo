from ghrah.agents import model_usage
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.communication.submission import Submission
from ghrah.core import open_core


def test_usage_deduplicates_calls_and_survives_interruption_and_reopen(tmp_path, monkeypatch):
    database = tmp_path / "core.sqlite3"
    now = 1_800_000_000
    monkeypatch.setattr(model_usage, "time", lambda: now - 2 * 86_400)
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("计量测试", "worker")
        (session,) = core.agents.sessions(agent.agent_id)
        core.messages.accept_external(
            "viewer",
            core.messages.default_target(agent.agent_id, session.session_id),
            Submission("msg", "测试用量"),
        )
        claim = core.messages.claim(core.agents.attach_run(agent.agent_id, "model-run"))
        received = MeteredReply("older-call", "old", "fixture", "响应", None, TokenUsage(86, 9, 10))
        core.usage.record(claim, received)
        monkeypatch.setattr(model_usage, "time", lambda: now)
        core.usage.record(claim, received)
        core.usage.record(
            claim,
            MeteredReply("recent-call", "new", "fixture", None, "INVALID_REPLY", TokenUsage(0, 0)),
        )
        core.messages.abort(agent.agent_id, claim.turn.turn_id)
    with open_core(database) as core:
        all_usage = core.usage.summary(agent.agent_id, "all", None)["totals"]
        assert all_usage["calls"] == all_usage["measured_calls"] == 2
        assert all_usage["input_tokens"] == 86
        assert all_usage["output_tokens"] == 9
        recent = core.usage.summary(agent.agent_id, "24h", None)["totals"]
        assert recent["calls"] == 1 and recent["input_tokens"] == 0
        assert recent["cache_read_tokens"] is None
