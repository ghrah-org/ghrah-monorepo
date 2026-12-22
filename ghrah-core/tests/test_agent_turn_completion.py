"""用真实组件登记、受管调用及 Agent 动作验证外部结束工具。"""

import hashlib
import json
import sqlite3
import tomllib
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import pytest
from ghrah.agent_management import AgentProvider
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.component_tools import ComponentAbility, ExecutorInstance
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import EXECUTE_TOOL
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import MessageKind
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.core_management import SCHEMES
from ghrah_kernel.integration.identity import Subject
from test_turn_actions import CONVERSATION
from test_turn_control import command

ACTION = "agent_turn_completion"
HOST = Subject("ghrah", "finish-host", "service").ref
CONTRACT = "demo.finish/v1"
FINISH = ToolRef("demo.finish", "0.1.0", "end_task")
READ = ToolRef("demo.finish", "0.1.0", "inspect")
RESULT = {"ends_turn": True}
RAW = b"""
format: ghrah.ability-definition
schema_version: '1'
identity: {namespace: demo, name: finish, version: '0.1.0'}
title: External
description: External operations
members:
  operations:
    end_task:
      title: Finish
      description: Complete my current turn
      entry: operations/end_task.py
      effects: ["agent:turn_completion"]
      input_schema: &empty {type: object, properties: {}, additionalProperties: false}
      output_schema: &output
        type: object
        properties: {ends_turn: {type: boolean}}
        required: [ends_turn]
        additionalProperties: false
      execution: &run {mode: request, timeout_ms: 5000, cancellation: cooperative,
                       on_revoke: drain, retry: never}
    inspect:
      title: Inspect
      description: Report status
      entry: operations/inspect.py
      input_schema: *empty
      output_schema: *output
      execution: *run
"""


class Port:
    """进程内组件通过 AgentProvider 回调，便于精确控制提交前的故障。"""

    def __init__(self, core, management):
        self.provider = AgentProvider(core, management, None, None)
        self.calls = []
        self.handler = self.finish

    async def execute(self, ref, address, arguments, approval, authorize):
        authorize()
        payload = {"ref": asdict(ref), "address": address.wire(), "arguments": arguments}
        self.calls.append(payload)
        return await self.handler(payload)

    async def request(self, args, principal=HOST, domain="domain", allowed=True):
        return await self.provider.invoke(
            principal,
            ACTION,
            args,
            permissions={ACTION} if allowed else set(),
            caller_domain_id=domain,
        )

    async def finish(self, payload):
        args = {"address": payload["address"], "summary": "外部工具已完成"}
        receipt = await self.request(args)
        assert receipt.value == {"accepted": True}
        return RESULT


SOURCE = ComponentAbility(
    FINISH.package,
    FINISH.version,
    "sha256:" + hashlib.sha256(RAW).hexdigest(),
    HOST,
    CONTRACT,
    ("inspect",),
    turn_completion=("end_task",),
)


@pytest.fixture
def runtime(tmp_path):
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        port = Port(core, management)
        registry = core.abilities.registry
        registry.declare(SOURCE, RAW)
        instance = ExecutorInstance(HOST, "domain", 1)
        registry.admit(instance)
        registry.register(instance, CONTRACT, (FINISH, READ), port.execute)
        yield core, management, port


def start(management, core, *, ref=FINISH, forwarded=False, dialogue=False):
    members = [dict(**asdict(ref), kind="operation")]
    if forwarded:
        members.append(dict(**asdict(EXECUTE_TOOL), kind="operation"))
    if dialogue:
        members.append(dict(**asdict(CONVERSATION), kind="operation"))
    receipt, _ = management.create("owner", request_id="create", name="worker", abilities=members)
    return core.agents.attach_run(receipt["agent_id"], "run")


def submit(core, run, key="first", kind=MessageKind.REQUEST):
    target = core.messages.default_target(run.agent_id)
    core.messages.accept_external_many("viewer", (target,), Submission(key, "任务"), kind=kind)
    return core.claim_next(run, 1)


class Model:
    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(self, *calls):
        self.calls = calls or (ToolCall("one", "end_task", {}),)
        self.steps = 0
        self.results = []

    async def step_for_turn(self, inputs, tools, call_id):
        self.steps += 1
        if self.steps == 1:
            for tool in tools:
                if tool.name == "end_task":
                    assert tool.ref == FINISH
                    assert tool.spec.parameters == {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    }
            return MeteredReply(call_id, "test", "model", None, None, None, self.calls)
        self.results = [x.value for x in inputs if isinstance(x, ToolResult)]
        return "继续迭代"


@pytest.mark.parametrize("forwarded", [False, True])
async def test_external_completion_skips_batch_and_agent_keeps_running(
    runtime, tmp_path, forwarded
):
    core, management, port = runtime
    run = start(management, core, forwarded=forwarded)
    agent = run.agent_id
    assert set(core.abilities.granted_members(agent)) == (
        {FINISH, EXECUTE_TOOL} if forwarded else {FINISH}
    )
    name, args = (
        ("execute_tool", {"ref": asdict(FINISH), "arguments": {}})
        if forwarded
        else ("end_task", {})
    )
    model = Model(ToolCall("one", name, args), ToolCall("two", name, args))
    turn = await core.run_claim(submit(core, run), model, TurnSignal())
    assert turn.reply.text == "外部工具已完成"
    assert model.steps == len(port.calls) == 1
    assert port.calls[0]["arguments"] == {}
    assert port.calls[0]["ref"] == asdict(FINISH)
    assert core.agents.get(agent).instance_id == run.instance_id
    with closing(sqlite3.connect(tmp_path / "core.db")) as db:
        rows = db.execute(
            "SELECT state, ends_turn, result FROM managed_tool_calls ORDER BY position"
        ).fetchall()
        assert [(s, e) for s, e, _ in rows] == [("returned", 1), ("pending", 0)]
        assert json.loads(rows[0][2]) == RESULT
        assert db.execute(
            "SELECT count(*) FROM messages WHERE sender_turn_id=?", (turn.turn_id,)
        ).fetchone() == (1,)
    with pytest.raises(CoreError, match="当前宿主"):
        await port.request({"address": port.calls[0]["address"]})
    notification = submit(core, run, "second", MessageKind.NOTIFICATION)
    second = await core.run_claim(notification, Model(ToolCall("next", name, args)), TurnSignal())
    assert second.turn_id != turn.turn_id and second.reply is None
    assert second.delivery.state == "completed" and len(port.calls) == 2


async def test_callback_checks_identity_scope_and_retry(runtime):
    core, management, port = runtime
    run = start(management, core)
    claim = submit(core, run)

    async def finish(payload):
        address = payload["address"]
        args = {"address": address}
        for kwargs in (
            dict(principal="other"),
            dict(domain="old"),
            dict(allowed=False),
            dict(domain=None),
        ):
            with pytest.raises(CoreError) as caught:
                await port.request(args, **kwargs)
            assert caught.value.code == "ACCESS_DENIED"
        for key, value in (
            ("agent_id", "other"),
            ("generation", 2),
            ("branch_id", "other"),
            ("binding_id", "other"),
            ("turn_id", "other"),
            ("position", 1),
        ):
            with pytest.raises(CoreError, match="当前宿主"):
                await port.request({"address": address | {key: value}})
        for invalid in ({}, args | {"agent_id": run.agent_id}, args | {"summary": 42}):
            with pytest.raises(CoreError) as caught:
                await port.request(invalid)
            assert caught.value.code == "INVALID_ARGUMENT"
        assert (await port.request(args)).reported_effect == "EFFECT_OCCURRED"
        assert (await port.request(args)).reported_effect == "NO_EFFECT"
        with pytest.raises(CoreError, match="不同"):
            await port.request(args | {"summary": "修改"})
        assert core.messages.require_claim(claim).reply is None
        return RESULT

    port.handler = finish
    model = Model(ToolCall("one", "end_task", {}, "当前可见文本"))
    result = await core.run_claim(claim, model, TurnSignal())
    assert result.reply.text == "当前可见文本"


@pytest.mark.parametrize(
    "case", ["ordinary", "no_request", "invalid", "revoke", "withdraw", "pause", "extra"]
)
async def test_no_implicit_or_stale_completion(runtime, case):
    core, management, port = runtime
    ref = READ if case == "ordinary" else FINISH
    run = start(management, core, ref=ref, dialogue=True)
    claim = submit(core, run)

    async def handler(payload):
        args = {"address": payload["address"]}
        if case == "ordinary":
            with pytest.raises(CoreError, match="当前宿主"):
                await port.request(args)
        elif case != "no_request":
            await port.request(args)
            if case == "invalid":
                return {}
            if case == "revoke":
                core.abilities.revoke(run.agent_id, ref)
            if case == "withdraw":
                core.abilities.registry.withdraw(core.abilities.registry.admitted(HOST))
            if case == "pause":
                core.messages.controls.request(run.agent_id, command(claim.turn, "pause"), "soft")
        return RESULT

    port.handler = handler
    model = Model(ToolCall("one", ref.member, {"agent_id": "other"} if case == "extra" else {}))
    result = await core.run_claim(claim, model, TurnSignal())
    if case == "pause":
        assert result.delivery.state == "paused" and result.reply is None
        core.messages.controls.request(run.agent_id, command(result, "resume"), "resume")
        result = await core.run_claim(core.claim_next(run, 1), model, TurnSignal())
    assert result.reply.text == "继续迭代" and model.steps == 2
    if case in ("ordinary", "no_request"):
        assert model.results == [RESULT]
    else:
        assert model.results == [
            {
                "error": {
                    "invalid": "INVALID_TOOL_OUTPUT",
                    "revoke": "ABILITY_DENIED",
                    "withdraw": "TOOL_UNAVAILABLE",
                    "pause": "TURN_PAUSED",
                    "extra": "INVALID_TOOL_ARGUMENTS",
                }[case]
            }
        ]
    assert len(port.calls) == (0 if case == "extra" else 1)


async def test_abort_wins_over_accepted_request(runtime):
    core, management, port = runtime
    run = start(management, core)
    claim = submit(core, run)

    async def abort(payload):
        await port.request({"address": payload["address"]})
        core.messages.controls.request(run.agent_id, command(claim.turn, "abort"), "abort")
        return RESULT

    port.handler = abort
    with pytest.raises(CoreError) as caught:
        await core.run_claim(claim, Model(), TurnSignal())
    assert caught.value.code == "STALE_DELIVERY"
    current = core.messages.turn(run.agent_id, claim.turn.turn_id)
    assert current.reply is None and current.delivery.state == "interrupted"
    with pytest.raises(CoreError, match="当前宿主"):
        await port.request({"address": port.calls[0]["address"]})


def test_reserved_alias_requires_delegation(runtime):
    core, management, _ = runtime
    run = start(management, core, ref=READ)
    with pytest.raises(CoreError) as caught:
        core.abilities.bind(run.agent_id, "end_task", READ)
    assert caught.value.code == "TOOL_NAME_CONFLICT"


def test_release_must_explicitly_delegate(tmp_path):
    with open_core(tmp_path / "core.db") as core:
        source = ComponentAbility(
            FINISH.package, FINISH.version, SOURCE.digest, HOST, CONTRACT, ("end_task",)
        )
        with pytest.raises(CoreError, match="执行方式"):
            core.abilities.registry.declare(source, RAW)


def test_turn_actions_only_in_agent_scheme():
    root = Path(__file__).parents[1]
    actions = {"agent_turn_pause", "agent_turn_resume", "agent_turn_abort", ACTION}
    expected = next(s["actions"] for s in SCHEMES if s["name"] == "agent")
    assert actions <= set(expected)
    assert not any(f"project_{action}" in expected for action in actions)
    assert "agent_turn_start" not in expected
    for file in ("core-abilities.toml", "core-management.toml"):
        config = tomllib.loads((root / file).read_text())
        if "providers" in config:
            config = config["providers"]["core-abilities"]
        schemes = config["schemes"]
        assert schemes["agent"]["actions"] == expected
        assert [k for k, v in schemes.items() if actions.intersection(v["actions"])] == ["agent"]
