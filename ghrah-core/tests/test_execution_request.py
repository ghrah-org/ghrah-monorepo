"""主动申请的执行契约与模型视图。"""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.requests import check_ruling
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.tool_approval import DirectPlan
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from test_component_tools import DEFINITION, DIALOGUE, FIRST, REF, SOURCE, Loopback

RAW = DEFINITION.replace(
    b"      input_schema:", b"      effects: [demo:write]\n      input_schema:"
)
REQUEST = replace(
    SOURCE,
    digest="sha256:" + sha256(RAW).hexdigest(),
    readonly=(),
    requests=(("echo", "demo_write"),),
)


@pytest.mark.parametrize(
    "ruling",
    [
        {"decision": "REQUESTABLE", "plan_id": "unexpected"},
        {"decision": "ALLOW"},
        {"decision": "ALLOW", "plan_id": "ok", "requestable": True},
        {"decision": "DENY", "requestable": False},
        {"decision": "DENY", "requestable": 1, "reason": "拒绝"},
        {"decision": "DENY", "requestable": True, "reason": "缺少计划"},
        {
            "decision": "DENY",
            "requestable": True,
            "reason": "拒绝",
            "plan": {"plan_id": "fake", "request_reason": "代填"},
        },
    ],
)
def test_ambiguous_ruling_never_authorizes(ruling):
    with pytest.raises(CoreError) as failure:
        check_ruling(ruling)
    assert failure.value.code == "INVALID_TOOL_OUTPUT"


@pytest.mark.parametrize(
    "change",
    [
        {"target": ""},
        {"impact": None},
        {"impact": "x" * 513},
        {"principal": "fake"},
        {"effects": ["fs:read"]},
        {"operation": "other"},
        {"request_reason": "代填"},
    ],
)
def test_operation_request_requires_bounded_target_and_impact(change):
    plan = {"plan_id": "p1", "target": "本室", "impact": "写入"}
    ruling = {"decision": "DENY", "reason": "请确认", "requestable": True, "plan": plan}
    assert check_ruling(ruling, generic=True) == ruling
    with pytest.raises(CoreError) as failure:
        check_ruling({**ruling, "plan": {**plan, **change}}, generic=True)
    assert failure.value.code == "INVALID_TOOL_OUTPUT"


def test_cannot_repurpose_a_business_parameter(tmp_path):
    raw = RAW.replace(b"properties: {value:", b"properties: {request_reason:", 1)
    with open_core(tmp_path / "core.db") as core, pytest.raises(CoreError, match="执行方式"):
        core.abilities.registry.declare(
            replace(REQUEST, digest="sha256:" + sha256(raw).hexdigest()), raw
        )


async def test_direct_execution_and_denial_without_human_channel(tmp_path):
    calls = []
    plans = []
    ruling = {"decision": "ALLOW", "plan_id": "fixed"}

    async def plan(ref, address, arguments):
        plans.append(arguments)
        return ruling

    async def execute(ref, address, arguments, approval, authorize):
        authorize()
        calls.append((arguments, approval))
        return arguments

    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        registry = core.abilities.registry
        registry.declare(REQUEST, RAW)
        registry.admit(FIRST)
        registry.register(FIRST, REQUEST.contract, (REF,), execute, plan)
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (REF, DIALOGUE):
            core.abilities.grant(agent, ref)
        core.abilities.bind(agent, "echo", REF)
        context, _ = core.contexts.create_branch(agent, "组件工具", "create")
        run = core.agents.attach_run(agent, "instance")
        business = {"value": "test"}
        requested = {**business, "request_reason": "申请执行"}

        async def invoke(key, args, expected):
            target = BranchTarget(agent, context["branch_id"])
            core.messages.accept_external("viewer", target, Submission(key, "Test"))
            claim = core.claim_next(run, 1)
            model = Loopback(expected, arguments=args)
            done = await core.run_claim(claim, model, TurnSignal())
            assert done.reply.text == "完成"
            assert "request_reason" in model.declaration[2]["properties"]
            assert (
                "request_reason"
                not in core.abilities.catalog.tool_spec(REF).parameters["properties"]
            )

        await invoke("direct", requested, business)
        assert calls == [(business, DirectPlan("fixed"))]
        ruling = {
            "decision": "DENY",
            "requestable": True,
            "reason": "需要确认",
            "plan": {"plan_id": "id"},
        }
        await invoke(
            "ordinary",
            business,
            {"effect": "none", "error": "ACCESS_DENIED", "reason": "需要确认", "requestable": True},
        )
        await invoke("no-channel", requested, {"error": "HUMAN_INPUT_UNAVAILABLE"})
        await invoke(
            "invalid", {**business, "request_reason": None}, {"error": "INVALID_TOOL_ARGUMENTS"}
        )
        assert plans == [business] * 3
        assert len(calls) == 1
        assert (
            core.usage._db.execute("SELECT count(*) FROM human_input_requests").fetchone()[0] == 0
        )
