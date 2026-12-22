"""从持久边界重开，验证原轮次、原工具和跨轮通知之间的关系。"""

from contextlib import closing
from dataclasses import replace

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.entity.model_usage import MeteredReply, TokenUsage
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service import iteration
from ghrah.legacy.agents.service import turn_service as turn_executor
from ghrah.legacy.agents.service.managed_tools import ManagedToolLedger
from ghrah.legacy.agents.service.model_decision import adopt_decision
from ghrah.legacy.agents.service.model_receipts import receive
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from test_iteration_inputs import CONVERSATION, ECHO, _session, _tools


class PowerLossError(Exception):
    """模拟进程在两次提交之间退出。"""


def _stop(*args, **kwargs):
    raise PowerLossError


class Model:
    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(self):
        self.steps = []

    async def step_for_turn(self, inputs, tools, call_id):
        self.steps.append(inputs)
        if len(self.steps) == 1:
            return MeteredReply(
                call_id,
                "endpoint",
                "model",
                None,
                None,
                TokenUsage(15, 4),
                (ToolCall("first", "echo", {}), ToolCall("second", "echo", {})),
            )
        return "完成"


def _publish(core, echo):
    core.abilities.replace_package_members(
        {ECHO: echo}, (), conversations=(CONVERSATION,), readonly=(ECHO,)
    )


@pytest.mark.parametrize(
    "boundary", ["prepared", "received", "planned", "running", "returned", "adopted", "final"]
)
async def test_reopen_same_turn(tmp_path, monkeypatch, boundary):
    path = tmp_path / "core.db"
    model = Model()
    invoked = []

    async def echo(run, arguments):
        invoked.append(core.active_managed_call(run).position)
        return {"position": invoked[-1]}

    with _session(path) as (core, target, run), monkeypatch.context() as patch:
        _tools(core, run.agent_id, echo)
        claim = core.messages.claim(run)
        db = core.usage._db
        if boundary == "prepared":
            patch.setattr(iteration.asyncio, "sleep", _stop)
        elif boundary == "received":
            patch.setattr(turn_executor, "adopt_decision", _stop)
        elif boundary == "planned":
            patch.setattr(ManagedToolLedger, "start", _stop)
        elif boundary == "running":
            patch.setattr(ManagedToolLedger, "finish", _stop)
        elif boundary == "returned":
            patch.setattr(ManagedToolLedger, "adopt", _stop)
        elif boundary == "adopted":
            original = turn_executor.next_reply

            async def stop_on_second(*args, **kwargs):
                if model.steps:
                    raise PowerLossError
                return await original(*args, **kwargs)

            patch.setattr(turn_executor, "next_reply", stop_on_second)
        else:
            patch.setattr(core.messages, "complete", _stop)
        with pytest.raises(PowerLossError):
            await core.run_claim(claim, model, TurnSignal())
        if boundary == "returned":
            ledger = ManagedToolLedger(db)
            first = ledger.batch(claim, 1)[0]
            ledger.finish(claim, first, {"position": 0}, None)
            with pytest.raises(CoreError) as failure:
                ledger.finish(claim, first, {"position": 1}, None)
            assert failure.value.code == "IDEMPOTENCY_CONFLICT"
            assert (
                db.execute(
                    "SELECT kind FROM agent_events ORDER BY position DESC LIMIT 1"
                ).fetchone()[0]
                == "tool_received"
            )

    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)):
        _publish(core, echo)
        run = core.agents.attach_run(target.agent_id, "restart")
        resumed = core.messages.claim(run)
        assert resumed.turn.turn_id == claim.turn.turn_id
        assert resumed.turn.delivery.execution_generation == 2
        done = await core.run_claim(resumed, model, TurnSignal())
        assert done.reply.text == "完成"
        assert core.messages.claim(run) is None
        assert len(model.steps) == 2
        if boundary == "received":
            assert tuple(
                core.usage._db.execute(
                    "SELECT model_generation,execution_generation FROM managed_tool_calls LIMIT 1"
                ).fetchone()
            ) == (1, 2)
        assert core.usage._db.execute("SELECT execution_generation FROM model_usage").fetchone()[
            0
        ] == (2 if boundary == "prepared" else 1)
        assert invoked == [0, 1]
        first = (
            {"error": "TOOL_INTERRUPTED", "effect": "unknown"}
            if boundary == "running"
            else {"position": 0}
        )
        assert model.steps[1][-2:] == (
            ToolResult("first", first),
            ToolResult("second", {"position": 1}),
        )
        db = core.usage._db
        for table, count in (
            ("turns", 1),
            ("delivery_consumptions", 1),
            ("model_iterations", 2),
            ("model_usage", 1),
            ("model_receipts", 2),
            ("managed_tool_calls", 2),
        ):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == count
        assert (
            db.execute("SELECT count(*) FROM agent_events WHERE kind='tool_returned'").fetchone()[0]
            == 2
        )
        with pytest.raises(CoreError):
            receive(db, claim, "expired", "迟到")


async def test_competing_model_receipts(tmp_path, monkeypatch):
    async def echo(run, arguments):
        pytest.fail("未采用的工具计划不得执行")

    with _session(tmp_path / "core.db") as (core, target, run):
        _tools(core, run.agent_id, echo)
        claim = core.messages.claim(run)
        monkeypatch.setattr(turn_executor, "adopt_decision", _stop)
        db = core.usage._db
        with pytest.raises(PowerLossError):
            await core.run_claim(claim, Model(), TurnSignal())
        call_id, request = db.execute("SELECT call_id,request_id FROM model_attempts").fetchone()
        reply = MeteredReply(
            call_id,
            "endpoint",
            "model",
            None,
            None,
            TokenUsage(15, 4),
            (ToolCall("first", "echo", {}), ToolCall("second", "echo", {})),
        )
        receive(db, claim, call_id, reply)
        with pytest.raises(CoreError) as conflict:
            receive(db, claim, call_id, "冲突")
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        with transaction(db):
            db.execute(
                "INSERT INTO model_attempts VALUES(?,?,?,1,'dispatched')",
                ("other", request, run.instance_id),
            )
        core.action_chains.step(
            claim,
            "model_requested",
            expected_head=core.action_chains.head(claim.turn),
            call_id="other",
        )
        receive(db, claim, "other", "第二份成功")
        head = core.action_chains.head(claim.turn)
        state = iteration.initial_state(core.messages, claim)
        args = (core.usage, core.action_chains, ManagedToolLedger(db), claim)
        node = adopt_decision(*args, head, state, "第二份成功", "other", (), set(), managed=True)
        assert core.usage.reply_text(node) == "第二份成功"
        with pytest.raises(CoreError) as failure:
            adopt_decision(
                *args, node, state, reply, call_id, claim.tool_policy.managed, set(), managed=True
            )
        assert failure.value.code == "STALE_RECEIPT"
        assert core.action_chains.head(claim.turn) == node
        assert db.execute("SELECT count(*) FROM managed_tool_calls").fetchone()[0] == 0
        assert db.execute("SELECT sum(adopted) FROM model_receipts").fetchone()[0] == 1


@pytest.mark.parametrize("task_id", ["render", "async-ask"])
async def test_background_result_is_a_new_delivery(tmp_path, task_id):
    path = tmp_path / "core.db"
    addresses = []
    denial = {"effect": "none", "error": "ACCESS_DENIED", "denial_id": "d1", "resource": "output"}

    async def echo(run, arguments):
        addresses.append(core.active_managed_call(run))
        return {"task_id": task_id} if len(addresses) == 1 else denial

    model = Model()
    with _session(path) as (core, target, run):
        _tools(core, run.agent_id, echo)
        original = await core.run_next(run, model)
        assert original.reply.text == "完成"
        assert model.steps[1][-2:] == (
            ToolResult("first", {"task_id": task_id}),
            ToolResult("second", denial),
        )
        assert tuple(
            core.usage._db.execute(
                "SELECT effect_state,error_code FROM managed_tool_calls WHERE position=1"
            ).fetchone()
        ) == ("none", "ACCESS_DENIED")
        source = addresses[0]
        deliver = core.messages.background_results.deliver
        for invalid in (
            replace(source, generation=2),
            replace(source, branch_id="other"),
            addresses[1],
        ):
            with pytest.raises(CoreError):
                deliver(invalid, task_id, "artifact:1", "结果")
        core.messages.accept_external("viewer", target, Submission("next", "检查结果"))
        receipt = deliver(source, task_id, "artifact:1", "结果", purpose="supplement")
        assert receipt.created and receipt.item.turn_id is None
        assert receipt.item.delivery.result_ref == "artifact:1"
        assert receipt.item.message.sender_turn_id == original.turn_id

    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)):
        _publish(core, echo)
        run = core.agents.attach_run(target.agent_id, "restart")
        deliver = core.messages.background_results.deliver
        replay = deliver(source, task_id, "artifact:1", "结果", purpose="supplement")
        assert not replay.created and replay.item.delivery == receipt.item.delivery
        with pytest.raises(CoreError) as conflict:
            deliver(source, task_id, "artifact:1", "不同", purpose="supplement")
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        consumer = await core.run_next(run, model)
        assert consumer.turn_id != original.turn_id and consumer.reply.text == "完成"
        assert model.steps[-1][-1].text == "结果"
        assert core.messages.claim(run) is None
        row = core.usage._db.execute("""SELECT r.turn_id,r.result_ref,c.turn_id
             FROM background_results r
             JOIN delivery_consumptions c USING(delivery_id)""").fetchall()
        assert [tuple(item) for item in row] == [(original.turn_id, "artifact:1", consumer.turn_id)]


async def test_legacy_completion_survives_restart_without_conversation(tmp_path, monkeypatch):
    path = tmp_path / "core.db"
    calls = []

    class Legacy:
        supports_conversation = False

        async def step(self, inputs, tools):
            calls.append("model")
            return ToolCall("finish", "echo", {})

    async def echo(run, arguments):
        calls.append("tool")
        return TurnCompletion("工具已完成")

    with _session(path) as (core, target, run), monkeypatch.context() as patch:
        _tools(core, run.agent_id, echo)
        patch.setattr(core.messages, "complete", _stop)
        with pytest.raises(PowerLossError):
            await core.run_next(run, Legacy())

    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)):
        _publish(core, echo)
        run = core.agents.attach_run(target.agent_id, "restart")
        assert (await core.run_next(run, Legacy())).reply.text == "工具已完成"
        assert calls == ["model", "tool"]
