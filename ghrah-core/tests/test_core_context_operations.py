import json
import sqlite3
from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.directory import AgentTemplate, ProjectAgentSource
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.chat.actor import ModelError
from ghrah.communication.records import BranchTarget
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.project_runtime.project_agents import ProjectAgents
from ghrah_core.project_runtime.room_messages import RoomMessages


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


def test_create_branch_reuses_init_and_pins_current_agent_defaults(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("协作者", "worker").agent_id
        sessions = core.agents.sessions(agent)
        (session,) = sessions
        default, created = core.contexts.ensure_default_branch(agent)
        assert created
        assert core.contexts.ensure_default_branch(agent) == (default, False)

        first, created = core.contexts.create_branch(agent, "分支一", "first")
        assert created
        core.agents.update_config(
            agent, expected_revision=0, model_endpoint="next", system_prompt="新的默认配置"
        )
        second, created = core.contexts.create_branch(agent, "分支二", "second")
        assert created
        assert core.agents.sessions(agent) == sessions
        assert first["branch_id"] != second["branch_id"]
        assert first["base_node_id"] == second["base_node_id"] == default.head_node_id
        for branch, endpoint in ((first, None), (second, "next")):
            nodes = core.action_chains.history(agent, session.session_id, branch["branch_id"])
            assert [node.kind for node in nodes] == ["configuration_changed", "root"]
            assert nodes[0].parent_node_id == default.head_node_id
            config = core.contexts.configuration(agent, session.session_id, branch["branch_id"])
            assert config["configuration"]["model_endpoint"] == endpoint
        assert core.contexts.create_branch(agent, "分支一", "first") == (first, False)
        with pytest.raises(CoreError) as conflict:
            core.contexts.create_branch(agent, "分支二", "first")
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        with pytest.raises(CoreError) as duplicate:
            core.contexts.create_branch(agent, "分支一", "new-request")
        assert duplicate.value.code == "BRANCH_NAME_CONFLICT"

    with open_core(database) as core:
        assert core.contexts.create_branch(agent, "分支二", "second") == (second, False)
        assert core.contexts.ensure_default_branch(agent) == (default, False)


def test_room_core_actions_use_branch_address_and_current_head(tmp_path):
    with open_core(tmp_path / "core.sqlite3") as core:
        project_id, room_id, other_room_id = "a" * 32, "b" * 32, "c" * 32
        agent_id, _ = core.agents.create_project_agent(
            ProjectAgentSource(project_id, "1" * 32, "fingerprint", 1, 1, 0),
            AgentTemplate("template"),
            tuple,
        )
        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools))
        room_api = RoomMessages(core)
        scope = {"project_id": project_id, "agent_id": agent_id, "room_id": room_id}
        with pytest.raises(CoreError) as invalid_room:
            api.invoke("project_agent_branch_default", {**scope, "room_id": "unrecognized-room"})
        assert invalid_room.value.code == "INVALID_ARGUMENT"
        assert len(core.agents.sessions(agent_id)) == 1
        default = api.invoke("project_agent_branch_default", scope)
        assert default.reported_effect == "EFFECT_OCCURRED"
        assert "session_id" not in default.value
        assert (
            api.invoke("project_agent_branch_default", scope).value["branch_id"]
            == (default.value["branch_id"])
        )
        assert api.invoke("project_agent_branch_default", scope).reported_effect == "NO_EFFECT"
        other = api.invoke("project_agent_branch_default", {**scope, "room_id": other_room_id})
        standalone = api.invoke(
            "project_agent_branch_default", {"project_id": project_id, "agent_id": agent_id}
        )
        init = default.value["init_node_id"]
        assert other.value["init_node_id"] == standalone.value["init_node_id"] == init
        assert len({value.value["head_node_id"] for value in (default, other, standalone)}) == 3

        create = {**scope, "name": "Room 新分支", "request_id": "create"}
        branch = api.invoke("project_agent_branch_create", create).value
        assert branch["base_node_id"] == default.value["head_node_id"]
        assert api.invoke("project_agent_branch_create", create).reported_effect == "NO_EFFECT"
        assert branch["room_id"] == room_id and "session_id" not in branch
        target = {**scope, "branch_id": branch["branch_id"]}
        original_head = branch["head_node_id"]
        assert room_api.check_branch(**target).value["head_node_id"] == original_head
        config = api.invoke("project_agent_branch_configuration", target).value
        assert config["head_node_id"] == original_head
        directory = api.invoke("project_agent_branch_directory", scope).value
        assert directory["init_node_id"] == branch["init_node_id"] == init
        listing = directory["items"]
        assert {row["branch_id"] for row in listing} == {
            default.value["branch_id"],
            branch["branch_id"],
        }
        assert all("session_id" not in row for row in listing)

        page = api.invoke("project_agent_chain_history", {**target, "limit": 2}).value
        configuration, isolated_root = page["items"]
        assert configuration["parent_node_id"] == isolated_root["node_id"]
        assert isolated_root["parent_node_id"] == init
        start = api.invoke("project_agent_chain_history", {**target, "before": page["next_cursor"]})
        (logical_root,) = start.value["items"]
        assert logical_root["node_id"] == init and logical_root["parent_node_id"] is None
        assert logical_root["branch_id"] is None and start.value["next_cursor"] is None
        empty = api.invoke("project_agent_chain_history", {**target, "before": "00"})
        assert empty.value["items"] == []
        other_root = api.invoke(
            "project_agent_chain_node",
            {
                **scope,
                "room_id": other_room_id,
                "branch_id": other.value["branch_id"],
                "node_id": init,
            },
        )
        assert other_root.value["node_id"] == init
        with pytest.raises(CoreError) as hidden_root:
            api.invoke(
                "project_agent_chain_node",
                {**target, "node_id": other.value["head_node_id"]},
            )
        assert hidden_root.value.code == "NODE_NOT_FOUND"

        fork = api.invoke(
            "project_agent_chain_fork",
            {**target, "node_id": init, "request_id": "from-init", "name": "从共享起点创建"},
        )
        assert fork.value["init_node_id"] == init
        assert fork.value["base_node_id"] == isolated_root["node_id"]

        request = {**target, "allow_new": True, "text": "第一轮", "client_request_id": "first-turn"}
        first = room_api.append(**request).value["deliveries"][0]
        second = room_api.append(
            **{**request, "text": "第二轮", "client_request_id": "second-turn"}
        ).value["deliveries"][0]
        assert first["branch_id"] == second["branch_id"] == branch["branch_id"]
        assert "session_id" not in first
        assert room_api.append(**{**request, "branch_id": default.value["branch_id"]}).value[
            "deliveries"
        ] == [first]
        with pytest.raises(CoreError) as invalid:
            room_api.append(
                **{**request, "room_id": other_room_id, "client_request_id": "out-of-room"}
            )
        assert invalid.value.code == "BRANCH_NOT_FOUND"

        run = core.agents.attach_run(agent_id, "room-run")
        claim = core.messages.claim(run)
        assert claim.turn.turn_id == first["turn_id"]
        assert core.messages.context(claim) == ()
        core.messages.complete(claim, "第一轮回复")
        head = room_api.check_branch(**target).value["head_node_id"]

        claim = core.messages.claim(run)
        assert claim.turn.turn_id == second["turn_id"]
        assert [entry.text for entry in core.messages.context(claim)] == ["第一轮", "第一轮回复"]
        top = api.invoke("project_agent_chain_history", target).value["items"][0]
        assert top["kind"] == "turn_started" and top["parent_node_id"] == head
        assert "session_id" not in top
        detail = api.invoke("project_agent_chain_node", {**target, "node_id": top["node_id"]}).value
        assert detail["node_id"] == top["node_id"] and "session_id" not in detail
        with pytest.raises(CoreError) as hidden:
            api.invoke("project_agent_chain_history", {**target, "room_id": other_room_id})
        assert hidden.value.code == "BRANCH_NOT_FOUND"

        core.messages.complete(claim, "第二轮回复")
        transcript = api.invoke("project_agent_branch_transcript", target).value["turns"]
        assert [item["text"] for item in transcript] == ["第一轮", "第二轮"]
        assert all("session_id" not in item for item in transcript)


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
