import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.ask import ASK, ASK_KIND, ask_answers
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication import human_input
from ghrah.legacy.communication.records import BranchTarget, RoomAddress, TurnControlCommand
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError

_DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")
_QUESTIONS = [
    {"id": "text", "prompt": "补充什么？", "kind": "text"},
    {
        "id": "choice",
        "prompt": "选哪些？",
        "kind": "choice",
        "multiple": True,
        "options": [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}],
    },
]


def _publish(core):
    async def direct(*_):
        raise AssertionError("Ask 应通过启动前的等待续点执行")

    core.abilities.replace_package_members(
        {ASK: direct}, (), conversations=(_DIALOGUE,), readonly=(ASK,)
    )


@pytest.mark.parametrize(
    "decision", ["responded", "held", "cancelled", "expired", "abort", "orphaned"]
)
@pytest.mark.parametrize("independent", [False, True], ids=["room", "independent"])
async def test_durable_input_releases_slot_and_reloads_original_call(
    tmp_path, monkeypatch, decision, independent
):
    held = decision == "held"
    if held:
        decision = "responded"
    database = tmp_path / "core.sqlite3"
    room = None if independent else RoomAddress("project", "room")
    other = RoomAddress("project", "other")
    clock = [1000]
    monkeypatch.setattr(human_input, "time", lambda: clock[0])
    tool_results = []
    model_calls = []

    async def available(kind):
        assert kind == ASK_KIND
        return True

    class Model:
        supports_tool_calls = supports_conversation = managed_tool_calls = True

        async def step_for_turn(self, inputs, tools, call_id):
            if isinstance(inputs[-1], ToolResult):
                tool_results.append(inputs[-1])
                return "已继续"
            text = inputs[-1].text
            model_calls.append(text)
            if text != "询问":
                return "已执行"
            assert [tool.name for tool in tools] == ["ask"]
            return MeteredReply(
                call_id,
                "endpoint",
                "model",
                None,
                None,
                None,
                (ToolCall("original-call", "ask", {"questions": _QUESTIONS}),),
            )

    def pending(core):
        requests = core.messages.human_inputs
        if room is None:
            return requests.latest(agent, branch_id, first.turn_id, kind=ASK_KIND)
        return requests.pending(room, (first.turn_id,), kind=ASK_KIND)[first.turn_id]

    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        for ref in (ASK, _DIALOGUE):
            core.abilities.catalog.install(
                AbilityPackage(ref.package, ref.version, (ToolSpec(ref.member, ref.member),))
            )
        _publish(core)
        agent = core.agents.create("助手", "worker").agent_id
        branch, _ = core.contexts.create_branch(agent, "测试对话", "context")
        branch_id = branch["branch_id"]
        other_branch, _ = core.contexts.create_branch(agent, "other", "other")
        for ref in (ASK, _DIALOGUE):
            core.abilities.grant(agent, ref)
        core.abilities.bind(agent, "ask", ASK)
        address = BranchTarget(agent, branch_id)
        snapshot = core.contexts.configuration(agent, address.branch_id)
        ref = asdict(ASK)
        core.contexts.configure(
            agent,
            address.branch_id,
            snapshot["head_node_id"],
            {
                **snapshot["configuration"],
                "abilities": [ref],
                "tool_mode": "override",
                "bindings": [{"name": "ask", "ref": ref}],
            },
            "select-ask",
        )
        first, queued, independent = (
            core.messages.accept_external_many(
                "viewer",
                (BranchTarget(agent, target_branch),),
                Submission(key, content),
                room=scope,
            ).deliveries[0]
            for key, content, scope, target_branch in (
                ("first", "询问", room, branch_id),
                ("queued", "线内排队", room, branch_id),
                ("other", "另一分支", other, other_branch["branch_id"]),
            )
        )
        run = core.agents.attach_run(agent, "first-instance")
        claim = core.claim_next(run, 1)
        assert first.delivery.delivery_id == claim.turn.delivery.delivery_id
        first = claim.turn
        parked = await core.run_claim(claim, Model(), TurnSignal(), human_input=available)
        assert parked.delivery.error == "WAITING_HUMAN_INPUT"
        scope = {"agent_id": agent, "branch_id": branch_id, "turn_id": first.turn_id}
        waiting = core.history.turn(**scope)
        assert waiting["waits"][0]["status"] == "pending"
        request = pending(core)
        request_id = request["request_id"]
        control = (first.delivery.branch_id, first.turn_id, first.delivery.delivery_id, 1)
        with pytest.raises(CoreError) as failure:
            core.messages.controls.request(agent, TurnControlCommand(*control, "resume"), "resume")
        assert failure.value.code == "WAITING_HUMAN_INPUT"
        assert not core.messages.human_inputs.pending(other, (first.turn_id,), kind=ASK_KIND)
        next_claim = core.claim_next(run, 1)
        assert next_claim.turn.delivery.delivery_id == independent.delivery.delivery_id
        assert (await core.run_claim(next_claim, Model(), TurnSignal())).reply.text == "已执行"
        assert core.claim_next(run, 1) is None
        assert core.history.turn(**scope, through=waiting["through"]) == waiting
        with pytest.raises(CoreError, match="轮次不属于该分支"):
            core.history.turn(**{**scope, "branch_id": other_branch["branch_id"]})
        if held:
            core.messages.controls.request(
                agent, TurnControlCommand(*control, "hold", run.instance_id), "soft"
            )
        if decision == "abort":
            core.messages.controls.request(
                agent, TurnControlCommand(*control, "abort", run.instance_id), "abort"
            )

    if decision == "expired":
        clock[0] = request["expires_at"]
    if decision == "orphaned":
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "DELETE FROM turn_pauses WHERE delivery_id = ?", (first.delivery.delivery_id,)
            )
    with open_core(database) as core:
        _publish(core)
        inputs = core.messages.human_inputs

        def respond(scope, target_branch, value):
            return inputs.respond(
                scope,
                agent,
                target_branch,
                request_id,
                value,
                kind=ASK_KIND,
                normalize=ask_answers,
                turn_id=first.turn_id,
            )

        run = core.agents.attach_run(agent, "next-instance")
        if decision in ("abort", "orphaned"):
            assert core.claim_next(run, 1).turn.delivery.delivery_id == queued.delivery.delivery_id
            expected = "cancelled" if decision == "abort" else "orphaned"
            assert inputs.result(first.turn_id, 1, 0, kind=ASK_KIND)["status"] == expected
            return
        if decision != "expired":
            assert pending(core) == request
            assert core.claim_next(run, 1) is None
        answers = [{"id": "choice", "selected": ["b", "a"]}, {"id": "text", "text": "说明"}]
        payload = answers if decision == "responded" else None
        with pytest.raises(CoreError, match="没有此人类输入请求"):
            respond(other, other_branch["branch_id"], payload)
        if decision == "responded":
            with pytest.raises(CoreError):
                respond(room, branch_id, answers[:1])
        receipt, changed = respond(room, branch_id, payload)
        assert receipt["status"] == decision
        assert core.history.turn(**scope, through=waiting["through"]) == waiting
        assert core.history.turn(**scope)["waits"][0]["status"] == decision
        assert changed == (decision != "expired")
        assert respond(room, branch_id, payload) == (
            receipt,
            False,
        )
        if decision == "responded":
            with pytest.raises(CoreError) as failure:
                respond(room, branch_id, None)
            assert failure.value.code == "IDEMPOTENCY_CONFLICT"

    with open_core(database) as core:
        _publish(core)
        run = core.agents.attach_run(agent, "answer-instance")
        if held:
            assert core.claim_next(run, 1) is None
            assert not tool_results
            core.messages.controls.request(agent, TurnControlCommand(*control, "unhold"), "resume")
        resumed = core.claim_next(run, 1)
        assert resumed.turn.delivery.delivery_id == first.delivery.delivery_id
        assert resumed.turn.delivery.execution_generation == 2
        assert (await core.run_claim(resumed, Model(), TurnSignal())).reply.text == "已继续"
        assert core.claim_next(run, 1).turn.delivery.delivery_id == queued.delivery.delivery_id
        assert model_calls == ["询问", "另一分支"]
        (result,) = tool_results
        assert result.call_id == "original-call"
        assert result.value["request_id"] == request_id and result.value["status"] == decision
        if decision == "responded":
            assert result.value["answers"] == [answers[1], {"id": "choice", "selected": ["a", "b"]}]
