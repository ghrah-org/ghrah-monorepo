"""通过正式领取、派生和压缩路径核对可继承状态。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from unittest.mock import AsyncMock

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.content import ContentBlock
from ghrah.legacy.communication.records import BranchTarget, RoomAddress
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.room_model_assets import RoomModelAssets
from test_component_tools import DEFINITION, DIALOGUE, FIRST, REF, SOURCE, EchoHost


class _TwoTools:
    supports_conversation = managed_tool_calls = supports_tool_calls = True

    def __init__(self):
        self.requests = []

    async def step_for_turn(self, inputs, tools, call_id):
        self.requests.append(inputs)
        if isinstance(inputs[-1], ToolResult):
            return "原轮结尾"
        if inputs[-1].text == "初始请求":
            assert [tool.name for tool in tools] == ["echo"]
            calls = (
                ToolCall("one", "echo", {"value": "甲"}, "检查"),
                ToolCall("two", "echo", {"value": "乙"}, "预览"),
            )
            return MeteredReply(call_id, "model-a", None, None, None, None, calls)
        return "另一个回答"


class _Summary:
    async def step(self, inputs, tools):
        assert not tools and "初始请求" in inputs[-1].text
        reply = json.loads(inputs[-1].text)["turns"][0]["reply"]
        assert '"tool_call"' in reply and "甲" in reply and "乙" in reply
        return "摘要"


def _prepare(core):
    agent = core.agents.create("甲", "worker").agent_id
    target = core.messages.default_target(agent)
    scope = agent, target.branch_id
    host = EchoHost()
    registry = core.abilities.component_tools
    registry.register_definition(SOURCE, DEFINITION)
    registry.admit(FIRST)
    registry.register(FIRST, SOURCE.contract, (REF,), host.execute)
    core.abilities.grant(agent, DIALOGUE)
    core.abilities.grant(agent, REF)
    binding = core.abilities.bind(agent, "echo", REF)
    initial = core.contexts.configuration_snapshot(*scope)
    config = {
        **initial["configuration"],
        "abilities": [asdict(REF)],
        "tool_mode": "override",
        "bindings": [{"ref": asdict(REF), "name": "echo"}],
        "system_prompt": "第一版",
        "model_endpoint": "model-a",
        "model_options": {"temperature": 0.2},
    }
    choice, _ = core.contexts.configure(*scope, initial["head_node_id"], config, "settings")
    assert choice["configuration"]["bindings"][0]["binding_id"] == binding.binding_id
    return target, core.agents.attach_run(agent, "runner"), host, initial["head_node_id"], choice


@pytest.mark.parametrize("storage", ["hot", "sealed", "reopened"])
async def test_fork_matches_historical_state_on_either_side_of_summary(tmp_path, storage):
    path = tmp_path / "state.db"
    model = _TwoTools()
    with (
        open_core(path, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        target, run, host, root, choice = _prepare(core)
        agent, main = scope = target.agent_id, target.branch_id
        chains = core.action_chains
        core.messages.accept_external("viewer", target, Submission("first", "初始请求"))
        assert (
            await core.run_claim(core.claim_next(run, 1), model, TurnSignal())
        ).reply.text == "原轮结尾"
        assert len(host.calls) == 2
        nodes = chains.history(*scope)
        first = next(n for n in nodes if n.kind == "tool_returned" and n.call_id == "one")
        decision = next(n for n in reversed(nodes) if n.kind == "model_replied")
        initial_reply = nodes[0].node_id
        revised, _ = core.contexts.configure(
            *scope,
            initial_reply,
            {**choice["configuration"], "system_prompt": "第二版"},
            "new-prompt",
        )
        revision = revised["head_node_id"]
        for i in range(6):
            core.messages.accept_external("viewer", target, Submission(f"next-{i}", f"后续问题{i}"))
            core.messages.complete(core.messages.claim(run), f"后续回复{i}")
        before = chains.read_branch(*scope).head_node_id
        core.branch_compactions.submit(*scope, before, "compact")
        await core.branch_compactions.compact(core.claim_work(run, SlotLimits()), _Summary())
        after = chains.read_branch(*scope).head_node_id
        anchors = (root, first.node_id, initial_reply, revision, before, after)
        states = {node: core.contexts.state_at(*scope, node) for node in anchors}
        assert not states[root].context.entries
        assert states[revision].context == states[initial_reply].context
        assert states[revision].model == states[initial_reply].model
        assert states[revision].assembly.system_prompt == "第二版"
        assert states[initial_reply].assembly.system_prompt == "第一版"
        assert states[revision].model.model_options.temperature == 0.2
        assert states[revision].model.model_endpoint == "model-a"
        assert states[revision].ability.bindings[0].ref == REF
        partial = states[first.node_id].context.entries
        assert [entry.kind for entry in partial] == [
            "message_adopted",
            "model_replied",
            "tool_returned",
        ]
        assert [json.loads(call.arguments) for call in partial[1].declarations] == [
            {"value": "甲"},
            {"value": "乙"},
        ]
        assert partial[-1].decision_node_id == decision.node_id
        assert json.loads(partial[-1].result) == {"value": "甲"}
        assert states[after].context.summary.text == "摘要"
        assert states[after].context.entries == states[before].context.entries[-8:]
        assert states[before].context.summary is None
        assert len(states[before].context.entries) == 17
        fixed = core.history.state(agent_id=agent, branch_id=scope[1])
        assert fixed["state"]["context"]["summary"]["text"] == "摘要"
        if storage != "hot":
            assert core.archives.seal_branch(*scope, "archive")
            assert chains.nodes.archives.node(agent, first.node_id) == first
        core.agents.detach_run(run)

        def verify(runtime):
            assert (
                runtime.history.state(agent_id=agent, branch_id=scope[1], through=fixed["through"])
                == fixed
            )
            for index, node_id in enumerate(anchors):
                child, created = runtime.contexts.fork(
                    *scope, node_id, f"旁支{index}", f"fork-{index}"
                )
                assert created and child["head_node_id"] == node_id
                child_scope = agent, child["branch_id"]
                assert runtime.contexts.state_at(*child_scope, node_id) == states[node_id]
                assert runtime.messages.branch_mailbox(BranchTarget(*child_scope)) == ()
                if node_id == first.node_id:
                    side = child_scope
            assert len(model.requests) == 2 and len(host.calls) == 2
            assert runtime.action_chains.read_branch(*scope).head_node_id == after
            with pytest.raises(CoreError, match="节点不属于"):
                runtime.contexts.state_at(*side, after)
            with pytest.raises(CoreError, match="节点不属于"):
                runtime.contexts.fork(*scope, first.event_id, "事件", "event")
            run2 = runtime.agents.attach_run(agent, "next-run")
            assert runtime.claim_next(run2, 1) is None
            runtime.messages.accept_external(
                "viewer", BranchTarget(*side), Submission("branch", "继续")
            )
            claim = runtime.claim_next(run2, 1)
            (fragment,) = runtime.messages.context(claim)
            assert first.node_id in fragment.text and "甲" in fragment.text
            assert "乙" not in fragment.text and "原轮结尾" not in fragment.text
            assert claim.checkpoint is None
            runtime.messages.complete(claim, "完成")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM action_model_replies WHERE node_id=?", (decision.node_id,))
            assert runtime.contexts.state_at(*scope, after) == states[after]
            with pytest.raises(CoreError, match="历史内容缺失"):
                runtime.contexts.state_at(*scope, before)
            with pytest.raises(CoreError, match="历史内容缺失"):
                runtime.contexts.fork(*scope, before, "缺失", "missing")

        if storage != "reopened":
            verify(core)
            return
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM branch_configuration_snapshots")
    with open_core(path) as core:
        verify(core)


def test_missing_older_configuration_and_missing_required_version(tmp_path):
    path = tmp_path / "config.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("甲", "worker").agent_id
        branch = core.messages.default_target(agent).branch_id
        scope = agent, branch
        original = core.contexts.configuration(*scope)
        root = original["head_node_id"]
        changed, _ = core.contexts.configure(
            *scope, root, {**original["configuration"], "system_prompt": "独立版本"}, "prompt"
        )
        node = changed["head_node_id"]
        with closing(sqlite3.connect(path)) as db, db:
            old, new = [
                db.execute(
                    "SELECT ability,model,assembly FROM node_configurations WHERE node_id=?", (key,)
                ).fetchone()
                for key in (root, node)
            ]
            assert old[:2] == new[:2] and old[2] != new[2]
            db.execute("DELETE FROM configuration_parts WHERE digest=?", (old[2],))
            db.execute("DELETE FROM branch_configuration_snapshots")
        assert core.contexts.configuration_snapshot(*scope) == changed
        assert core.contexts.state_at(*scope, node).assembly.system_prompt == "独立版本"
        with pytest.raises(CoreError, match="配置引用缺失"):
            core.contexts.state_at(*scope, root)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM configuration_parts WHERE digest=?", (new[2],))
        with pytest.raises(CoreError, match="配置引用缺失"):
            core.contexts.configuration_snapshot(*scope)
        with pytest.raises(CoreError, match="配置引用缺失"):
            core.contexts.fork(*scope, node, "不可用", "missing")
        assert len(core.action_chains.branches(agent)) == 1


@pytest.mark.parametrize("withdraw", ["before_claim", "after_claim", "defaults"])
async def test_fork_does_not_inherit_access_or_switch_to_rebound_tool(tmp_path, withdraw):
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        target, run, host, _, choice = _prepare(core)
        agent = target.agent_id
        node = choice["head_node_id"]
        if withdraw == "defaults":
            saved, _ = core.contexts.configure(
                agent,
                target.branch_id,
                node,
                {**choice["configuration"], "tool_mode": "inherit", "bindings": []},
                "default-mode",
            )
            node = saved["head_node_id"]
        fork, _ = core.contexts.fork(agent, target.branch_id, node, "历史", "fork")
        side = BranchTarget(agent, fork["branch_id"])
        state = core.contexts.state_at(agent, side.branch_id, node)
        core.messages.accept_external("viewer", side, Submission("continue", "继续"))
        if withdraw == "after_claim":
            claim = core.claim_next(run, 1)
        core.abilities.revoke(agent, REF)
        core.abilities.grant(agent, REF)
        replacement = core.abilities.bind(agent, "echo", REF)
        assert (state.ability.bindings or state.ability.defaults)[
            0
        ].binding_id != replacement.binding_id
        if withdraw != "after_claim":
            claim = core.claim_next(run, 1)
        model = _TwoTools()
        result = await core.run_claim(claim, model, TurnSignal())
        assert result.delivery.error == "ABILITY_DENIED"
        assert not host.calls and not model.requests
        assert core.contexts.state_at(agent, side.branch_id, node) == state


def test_fork_keeps_attachment_origin_and_requires_fresh_lease(tmp_path):
    with open_core(tmp_path / "state.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("甲", "worker").agent_id
        main = core.messages.default_target(agent)
        run = core.agents.attach_run(agent, "run")
        room = RoomAddress("project", "source")
        blocks = (ContentBlock("image", "a" * 32),)
        core.messages.accept_external_many(
            "viewer", (main,), Submission("file", "", blocks), room=room
        )
        claim = core.claim_next(run, 1)
        node = core.action_chains.head(claim.turn)
        fork, _ = core.contexts.fork(agent, main.branch_id, node, "附件", "fork", checked=True)
        target = BranchTarget(agent, fork["branch_id"])
        core.messages.complete(claim, "稍后回复")
        assert core.archives.seal_branch(agent, main.branch_id, "cold")
        state = core.contexts.state_at(agent, target.branch_id, node)
        (entry,) = state.context.entries
        assert entry.message_id == claim.turn.message.message_id
        assert entry.message.blocks == blocks and entry.message.room == ("project", "source")
        assets = RoomModelAssets(core, None)

        def receive(project):
            core.messages.accept_external_many(
                "viewer", (target,), Submission(project, "继续"), room=RoomAddress(project, "next")
            )
            return core.claim_next(run, 1)

        current = receive("project")
        assert current.turn.delivery.exclusive
        context = core.messages.context(current)
        assert context == (entry.message,)
        with assets.lease(current, "domain", context) as token:
            assert token and token not in repr(state)
        with assets.lease(current, "domain", context) as other:
            assert other and other != token
        core.messages.complete(current, "可读")
        denied = receive("other")
        with pytest.raises(CoreError, match="其他项目"):
            with assets.lease(denied, "domain", core.messages.context(denied)):
                pytest.fail("跨项目引用不得领取附件")


@pytest.mark.parametrize("structured", [True, False])
async def test_completed_tool_history_is_reconstructed_after_restart(tmp_path, structured):
    from ghrah.legacy.agents.service.model_tool_wire import chat_dialogue, responses_dialogue
    from ghrah.legacy.chat.actor import Message

    path = tmp_path / "state.db"
    model = _TwoTools()
    with (
        open_core(path, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        target, run, host, *_ = _prepare(core)
        agent, branch = target.agent_id, target.branch_id
        core.messages.accept_external("viewer", target, Submission("first", "初始请求"))
        assert (await core.run_next(run, model)).reply.text == "原轮结尾"
        assert core.archives.seal_branch(agent, branch, "archive")
        assert len(host.calls) == 2
        core.agents.detach_run(run)

    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)):
        registry = core.abilities.component_tools
        registry.register_definition(SOURCE, DEFINITION)
        registry.admit(FIRST)
        registry.register(FIRST, SOURCE.contract, (REF,), host.execute)
        run = core.agents.attach_run(agent, "new")
        model.supports_tool_calls = structured
        model.prepare = AsyncMock(return_value="rev")
        core.messages.accept_external("viewer", target, Submission("follow", "继续"))
        turn = await core.run_next(run, model)
        assert turn.reply.text == "另一个回答"
        assert len(host.calls) == 2
        previous, follow = model.requests[-2:]
        if structured:
            assert follow == (*previous, Message("assistant", "原轮结尾"), Message("user", "继续"))
            assert chat_dialogue(follow)[2]["content"] == "检查\n预览"
            assert responses_dialogue(follow)[0][1]["content"] == "检查\n预览"
        else:
            assert all(isinstance(item, Message) for item in follow)
            assert follow[-1].text == "继续"
            evidence = follow[-2].text
            assert evidence.endswith("原轮结尾")
            assert all(s in evidence for s in ["检查", "预览", "one", "two", "甲", "乙"])
