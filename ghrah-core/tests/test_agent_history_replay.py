"""用无项目依赖的模型和工具，核对同一位置上的四类历史。"""

from dataclasses import asdict

import pytest
from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.legacy.agents.service.model_tool_wire import input_wire
from ghrah.legacy.chat.actor import ModelError
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from history_protocol_case import validator
from test_iteration_inputs import CONVERSATION, _extra, _queue, _session

CHECK, RENDER, PREVIEW = (ToolRef("studio", "1.0", key) for key in ("inspect", "render", "preview"))


def _settings(renderer):
    return {
        "tool_mode": "override",
        "abilities": [asdict(CHECK), asdict(renderer)],
        "bindings": [
            {"name": "inspect", "ref": asdict(CHECK)},
            {"name": renderer.member, "ref": asdict(renderer)},
        ],
    }


def _events(history, agent, through):
    after = 0
    result = []
    while after is not None:
        page = history.events(agent_id=agent, through=through, after=after, limit=2)
        result.extend(page["events"])
        after = page["next_after"]
    return result


def _check_replay(events, *views):
    # 独立按事件顺序推进每条分支，只按显式父节点共享状态。
    heads = {}
    paths = {None: []}
    for event in events:
        branch = event["branch_id"]
        if event["kind"] == "branch_created":
            heads[branch] = event["base_node_id"]
        if node := event["node_id"]:
            parent = event["base_node_id"]
            assert heads[branch] == parent
            heads[branch] = node
            paths[node] = paths[parent]
            if event["kind"] not in ("root", "configuration_changed"):
                paths[node] = [*paths[parent], node]
    for view in views:
        head = heads[view["branch_id"]]
        assert head == view["head_node_id"]
        entries = view["state"]["context"]["entries"]
        assert paths[head] == [item["node_id"] for item in entries]


async def test_poster_history_is_stable_across_fork_archive_and_restart(tmp_path):
    path = tmp_path / "poster.db"
    requests = []
    offered = []
    sources = []
    frozen = {}

    async def inspect(run, arguments):
        return "素材齐全"

    async def preview(run, arguments):
        pytest.fail("临时换版不能接管旧调用")

    async def render(run, arguments):
        sources.append(core.active_managed_call(run))
        anchor = core.history.state(**main)["head_node_id"]
        frozen["extra"] = _extra(core, target, "只预览，不发布").delivery.delivery_id
        _queue(
            core,
            target,
            "switch",
            model_endpoint="second",
            system_prompt="新提示",
            **_settings(PREVIEW),
        )
        child, created = core.contexts.fork(agent, target.branch_id, anchor, "旁支", "fork")
        assert created and child["head_node_id"] == anchor
        frozen["side"] = {"agent_id": agent, "branch_id": child["branch_id"]}
        frozen["anchor"] = anchor
        return {"task_id": "R17"}

    class Poster:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, tools, call_id):
            requests.append([input_wire(item) for item in inputs])
            offered.append([tool.name for tool in tools])
            if len(requests) == 1:
                frozen["issued"] = core.history.state(**main)
                raise ModelError("MODEL_CONNECTION_LOST")
            if len(requests) == 2:
                return MeteredReply(
                    call_id,
                    "first",
                    None,
                    None,
                    None,
                    None,
                    (ToolCall("check", "inspect", {}), ToolCall("draw", "render", {})),
                )
            if len(requests) == 3:
                frozen["late"] = _extra(core, target, "结算后再看").delivery.delivery_id
            return "完成"

    def views(history, through):
        return (
            history.state(**main, through=through),
            history.state(**side, through=through),
            history.turn(**first, through=through),
            history.iteration(**first, iteration=0, through=through),
            history.iteration(**first, iteration=1, through=through),
            _events(history, agent, through),
        )

    with _session(path) as (core, target, run):
        agent = run.agent_id
        main = asdict(target)
        handlers = {CHECK: inspect, RENDER: render, PREVIEW: preview}
        core.abilities.catalog.install(
            AbilityPackage(
                "studio", "1.0", tuple(ToolSpec(ref.member, ref.member) for ref in handlers)
            )
        )
        core.abilities.replace_package_members(
            handlers, (), conversations=(CONVERSATION,), readonly=tuple(handlers)
        )
        for ref in handlers:
            core.abilities.grant(agent, ref)
            core.abilities.bind(agent, ref.member, ref)
        base = core.contexts.configuration(agent, target.branch_id)
        core.contexts.configure(
            agent,
            target.branch_id,
            base["head_node_id"],
            {**base["configuration"], **_settings(RENDER)},
            "initial",
        )
        original = await core.run_next(run, Poster())
        assert original.reply.text == "完成"
        first = {**main, "turn_id": original.turn_id}
        side = frozen["side"]
        point = core.history.events(agent_id=agent)["through"]
        expected = views(core.history, point)
        current, child, turn, m1, m2, events = expected
        for action, value in (
            ("state", current),
            ("state", child),
            ("turn", turn),
            ("iteration", m1),
            ("iteration", m2),
        ):
            validator(f"agent_history_{action}", "output").validate(value)
        _check_replay(events, current, child)
        assert child["head_node_id"] == frozen["anchor"]
        assert child["state"]["model"]["model_endpoint"] == "first"
        assert child["state"]["assembly"]["system_prompt"] == "原提示"
        assert current["state"]["model"]["model_endpoint"] == "second"
        assert current["state"]["assembly"]["system_prompt"] == "新提示"
        assert core.messages.branch_mailbox(BranchTarget(**side)) == ()
        assert turn["state"] == "completed"
        assert [c["iteration"] for c in turn["consumptions"]] == [0, 1]
        assert turn["consumptions"][1]["delivery_id"] == frozen["extra"]
        assert m1["inputs"] == requests[0] == requests[1]
        assert len(m1["attempts"]) == 2
        assert m1["attempts"][0]["error_code"] == "MODEL_CONNECTION_LOST"
        assert m1["adopted_call_id"] == m1["attempts"][1]["call_id"]
        assert [t["status"] for t in m1["tools"]] == ["adopted", "adopted"]
        assert m1["configuration_node_id"] == child["configuration_node_id"]
        assert m2["configuration_node_id"] == current["configuration_node_id"]
        assert offered[0] == offered[1] and set(offered[0]) == {"inspect", "render"}
        assert set(offered[2]) == {"inspect", "preview"}
        assert m2["inputs"] == requests[2]
        for index, item in enumerate((m1, m2)):
            assert [t["name"] for t in item["policy"]["managed"]] == offered[index + 1]
            assert item["delivery_ids"] == [turn["consumptions"][index]["delivery_id"]]
        assert m2["inputs"][-3:] == [
            {"tool_result": {"call_id": "check", "value": "素材齐全"}},
            {"tool_result": {"call_id": "draw", "value": {"task_id": "R17"}}},
            {"role": "user", "text": "只预览，不发布"},
        ]
        assert m2["inputs"][0]["text"] == "新提示"
        fork_scope = {**side, "turn_id": original.turn_id, "through": point}
        prefix = core.history.iteration(**fork_scope, iteration=0)
        side_turn = core.history.turn(**fork_scope)
        validator("agent_history_turn", "output").validate(side_turn)
        validator("agent_history_iteration", "output").validate(prefix)
        _, cutoff, clipped = core.action_chains.inspection.scope(
            **fork_scope, head_id=child["head_node_id"]
        )
        anchor_position = next(e["position"] for e in events if e["node_id"] == frozen["anchor"])
        assert clipped and side_turn["state"] == "clipped"
        assert cutoff == anchor_position
        assert side_turn["visible_through"] == prefix["visible_through"] == cutoff
        assert side_turn["tools"] == prefix["tools"]
        assert prefix["clipped"] and [c["status"] for c in prefix["tools"]] == [
            "adopted",
            "clipped",
        ]
        assert prefix["tools"][1]["result"] is None
        with pytest.raises(CoreError, match="迭代"):
            core.history.iteration(**side, turn_id=original.turn_id, iteration=1)
        issued = frozen["issued"]
        assert issued == core.history.state(**main, through=issued["through"])
        (attempt,) = core.history.iteration(**first, iteration=0, through=issued["through"])[
            "attempts"
        ]
        assert attempt["status"] == "dispatched" and attempt["receipt"] is None
        received = next(e["position"] for e in events if e["kind"] == "tool_received")
        tool = core.history.iteration(**first, iteration=0, through=received)["tools"][0]
        assert tool["status"] == "received" and tool["node_id"] is None
        partial = next(
            e["position"]
            for e, n in zip(events, events[1:], strict=False)
            if e["batch_id"] == n["batch_id"]
        )
        with pytest.raises(CoreError, match="提交"):
            core.history.events(agent_id=agent, through=partial)
        receipt = core.messages.background_results.deliver(
            sources[0], "R17", "artifact:poster", "海报完成", purpose="supplement"
        )
        assert receipt.item.turn_id is None
        second = await core.run_next(run, Poster())
        follow = {**main, "turn_id": second.turn_id}
        assert second.turn_id != original.turn_id
        later = core.history.turn(**follow)["consumptions"]
        assert [c["delivery_id"] for c in later] == [
            frozen["late"],
            receipt.item.delivery.delivery_id,
        ]
        assert later[1]["source_turn_id"] == original.turn_id and later[1]["task_id"] == "R17"
        assert later[1]["result_ref"] == "artifact:poster" and later[1]["iteration"] == 0
        assert core.history.iteration(**follow, iteration=0)["inputs"] == requests[-1]
        assert requests[-1] == [
            *m2["inputs"],
            {"role": "assistant", "text": "完成"},
            {"role": "user", "text": "结算后再看"},
            {"role": "user", "text": "海报完成"},
        ]
        assert core.archives.seal_branch(agent, target.branch_id, "cold", keep_recent=1)
        assert views(core.history, point) == expected
        assert core.messages.claim(run) is None
    with open_core(path) as reopened:
        before = reopened.history.events(agent_id=agent)
        assert views(reopened.history, point) == expected
        assert reopened.history.turn(**follow)["consumptions"] == later
        assert reopened.history.events(agent_id=agent) == before
        assert len(requests) == 4 and len(sources) == 1
