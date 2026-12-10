import json
import sqlite3
from contextlib import closing

import pytest
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.chat.actor import ModelError
from ghrah.communication.records import BranchTarget
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError


def _send(core, run, session_id, request_id, text):
    return core.messages.accept_external(
        "viewer",
        core.messages.default_target(run.agent_id, session_id),
        Submission(request_id, text),
    )


def _history(core, run, session_id, count=6):
    for index in range(count):
        _send(core, run, session_id, f"history-{index}", f"第{index}条原始消息" * 12)
        core.messages.complete(core.messages.claim(run), f"第{index}条原始回复" * 12)


def test_create_context_and_fork_with_inherited_history(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("协作者", "worker").agent_id
        (original,) = core.agents.sessions(agent)
        run = core.agents.attach_run(agent, "instance")
        result, changed = core.contexts.create(agent, "新上下文", "create")
        new = result["session_id"]
        assert changed and new != original.session_id
        assert core.contexts.create(agent, "新上下文", "create") == (result, False)
        with pytest.raises(CoreError, match="请求标识"):
            core.contexts.create(agent, "其他上下文", "create")
        (main,) = core.action_chains.branches(agent, new)
        root = core.action_chains.node(agent, new, main.head_node_id)
        assert root.kind == "root"
        _history(core, run, new, 2)
        previous = core.action_chains.history(agent, new, main.branch_id)
        selected = previous[2]
        args = (agent, new, main.branch_id, selected.node_id, "回看", "fork")
        fork, changed = core.contexts.fork(*args)
        assert changed and fork["head_node_id"] == selected.node_id
        assert core.contexts.fork(*args) == (fork, False)
        with pytest.raises(CoreError, match="同名分支"):
            core.contexts.fork(*args[:-1], "duplicate-name")
        first = core.action_chains.history(agent, new, fork["branch_id"], limit=1)
        older = core.action_chains.history(agent, new, fork["branch_id"], before=selected.sequence)
        assert first + older == previous[2:]
        assert core.action_chains.history(agent, new, main.branch_id) == previous
        with pytest.raises(CoreError, match="节点不属于"):
            core.contexts.fork(
                agent, new, fork["branch_id"], previous[0].node_id, "错分支", "wrong"
            )
        with pytest.raises(CoreError, match="分支不存在"):
            core.contexts.fork(
                agent, original.session_id, main.branch_id, root.node_id, "错会话", "foreign"
            )
        with pytest.raises(CoreError, match="保留前缀"):
            core.contexts.create(agent, "room/reserved", "reserved")


async def test_compaction_reserves_agent_and_replaces_only_covered_model_history(tmp_path):
    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("协作者", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        session_id = session.session_id
        run = core.agents.attach_run(agent, "instance")
        _history(core, run, session_id)
        before = core.messages.mailbox(agent, session_id)
        _send(core, run, session_id, "next", "新一轮")
        job, accepted, changed = core.contexts.prepare(run, session_id, None, "compact")
        assert changed and accepted["state"] == "running"
        assert core.messages.claim(run) is None
        assert core.contexts.prepare(run, session_id, None, "compact") == (None, accepted, False)
        with pytest.raises(CoreError, match="正在执行"):
            core.contexts.prepare(run, session_id, None, "concurrent")

        class Model:
            async def step(self, inputs, tools):
                assert not tools
                assert inputs[0].role == "system"
                assert len(json.loads(inputs[1].text)["turns"]) == 2
                return MeteredReply(
                    "summary", "test", "mock", "旧对话摘要", None, TokenUsage(20, 4)
                )

        await core.contexts.compact(job, Model())
        done = core.contexts.status(agent, session_id, "compact")
        assert done["outcome"] == "compacted"
        assert done["through_sequence"] == str(before[1].delivery.sequence)
        assert core.messages.mailbox(agent, session_id)[:6] == before
        claim = core.messages.claim(run)
        assert claim.turn.message.text == "新一轮"
        context = core.messages.context(claim)
        assert context[0].text == "此前对话摘要：\n旧对话摘要"
        assert [message.text for message in context[1::2]] == [
            turn.message.text for turn in before[2:]
        ]
        with pytest.raises(CoreError, match="正在执行"):
            core.contexts.prepare(run, session_id, None, "processing")
        core.messages.complete(claim, "新回复")
        job, _, _ = core.contexts.prepare(run, session_id, None, "failed")
        assert job is not None

        class FailingModel:
            async def step(self, inputs, tools):
                raise ModelError("MODEL_TIMEOUT")

        await core.contexts.compact(job, FailingModel())
        assert core.contexts.status(agent, session_id, "failed")["error"] == "MODEL_TIMEOUT"
        stopped, _, _ = core.contexts.prepare(run, session_id, None, "stopped")
        core.contexts.fail(stopped, "CONTEXT_INTERRUPTED")

        class LateModel:
            async def step(self, inputs, tools):
                return "晚到的摘要"

        await core.contexts.compact(stopped, LateModel())
        assert core.contexts.status(agent, session_id, "stopped")["state"] == "failed"
        assert core.contexts.prepare(run, session_id, None, "interrupted")[0] is not None
    with open_core(database) as core:
        assert core.contexts.status(agent, session_id, "compact") == done
        assert (
            core.contexts.status(agent, session_id, "interrupted")["error"] == "CONTEXT_INTERRUPTED"
        )
        run = core.agents.attach_run(agent, "new-instance")
        _send(core, run, session_id, "after-restart", "重启后")
        assert (
            core.messages.context(core.messages.claim(run))[0].text == "此前对话摘要：\n旧对话摘要"
        )
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT purpose FROM model_usage").fetchone() == ("compaction",)


async def test_fork_inherits_only_checkpoints_covered_by_its_ancestors(tmp_path):
    class Model:
        async def step(self, _inputs, _tools):
            return "摘要含第二条"

    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("协作者", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        run = core.agents.attach_run(agent, "instance")
        _history(core, run, session.session_id)
        (main,) = core.action_chains.branches(agent, session.session_id)
        nodes = core.action_chains.history(agent, session.session_id, main.branch_id)
        first, second, *_ = [node for node in reversed(nodes) if node.kind == "turn_completed"]
        job, _, _ = core.contexts.prepare(run, session.session_id, None, "compress")
        assert job is not None
        await core.contexts.compact(job, Model())
        for key, base, expected in (
            ("early", first, ["第0条原始消息" * 12, "第0条原始回复" * 12]),
            ("late", second, ["此前对话摘要：\n摘要含第二条"]),
        ):
            fork, _ = core.contexts.fork(
                agent, session.session_id, main.branch_id, base.node_id, key, key
            )
            core.messages.accept_external_many(
                "viewer", (BranchTarget(agent, fork["branch_id"]),), Submission(key, "派生")
            )
            claim = core.messages.claim(run)
            assert [message.text for message in core.messages.context(claim)] == expected
            core.messages.complete(claim, "分支回复")
