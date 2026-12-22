"""用模型端口和持久记录核对输入边界、配置换版与原请求恢复。"""

import asyncio
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint, ToolCall
from ghrah.legacy.agents.service.model_tool_wire import call_wire, input_wire
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import ModelError
from ghrah.legacy.communication.records import TurnControlCommand
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.project_model import ProjectTextModel

CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")
ECHO = ToolRef("example", "1.0", "echo")


@contextmanager
def _session(path):
    with (
        open_core(path, templates=(AgentTemplate("worker", "first", "原提示"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "worker").agent_id
        core.abilities.grant(agent, CONVERSATION)
        target = core.messages.default_target(agent)
        run = core.agents.attach_run(agent, "run")
        core.messages.accept_external("viewer", target, Submission("start", "开始"))
        yield core, target, run


def _queue(core, target, key, **fields):
    scope = target.agent_id, target.branch_id
    before = core.contexts.configuration(*scope)
    config = before.get("pending_configuration", before["configuration"])
    args = (*scope, before["head_node_id"], {**config, **fields}, key)
    expected = before.get("configuration_revision")
    value, changed = core.contexts.configure(*args, expected_revision=expected)
    assert changed and value["head_node_id"] == before["head_node_id"]
    assert core.contexts.configure(*args, expected_revision=expected) == (value, False)
    return value


def _extra(core, target, key):
    return core.messages.accept_external(
        "viewer", target, Submission(key.encode().hex(), key, purpose="supplement")
    ).item


def _control(core, claim, action):
    turn = claim.turn
    d = turn.delivery
    cmd = TurnControlCommand(
        d.branch_id, turn.turn_id, d.delivery_id, d.execution_generation, action, d.instance_id
    )
    return core.messages.controls.request(d.agent_id, cmd, action)


def _tools(core, agent, echo):
    core.abilities.catalog.install(
        AbilityPackage(ECHO.package, ECHO.version, (ToolSpec("echo", "回声"),))
    )
    core.abilities.replace_package_members(
        {ECHO: echo}, (), conversations=(CONVERSATION,), readonly=(ECHO,)
    )
    core.abilities.grant(agent, ECHO)
    return core.abilities.bind(agent, "echo", ECHO)


@pytest.mark.parametrize("failure", [None, "MODEL_TOOLS_UNSUPPORTED", "TURN_BUDGET_EXHAUSTED"])
async def test_project_iteration_retry_and_switch_during_tool(tmp_path, monkeypatch, failure):
    path = tmp_path / "core.db"
    requests = []
    revisions = []
    effects = []

    async def echo(_run, _args):
        effects.append("echo")
        _extra(core, target, "工具等待中")
        _queue(
            core,
            target,
            "switch",
            model_endpoint="second",
            system_prompt="新提示",
            tool_mode="text_only",
            bindings=[],
            max_iterations=1 if failure == "TURN_BUDGET_EXHAUSTED" else 4,
        )
        return "回声结果"

    async def exchange(model, request, messages):
        endpoint = request["model_endpoint"]
        if "messages" not in request:
            revisions.append((endpoint, request["endpoint_revision"]))
            return {
                "revision": endpoint + "-r",
                "supports_tool_calls": endpoint == "first" or failure is None,
            }
        requests.append(request)
        if len(requests) == 1:
            _extra(core, target, "发出后")
            _queue(core, target, "during", system_prompt="过渡提示")
            raise ModelError("MODEL_CONNECTION_LOST")
        if len(requests) == 2:
            return {"tool_calls": [call_wire(ToolCall("call", "echo", {}))]}
        return {"text": "完成"}

    monkeypatch.setattr(ProjectTextModel, "_exchange", exchange)
    with _session(path) as (core, target, run):
        _tools(core, run.agent_id, echo)
        model = ProjectTextModel(None, "/model", "domain", run, None, None)
        result = await core.run_next(run, model)
        assert result.delivery.error == failure
        assert effects == ["echo"]
        assert revisions[:2] == [("first", None), ("first", "first-r")]
        first, retry = requests[:2]
        assert first["tools"][0]["name"] == "echo"
        assert first["call_id"] != retry["call_id"]
        assert {**first, "call_id": retry["call_id"]} == retry
        assert [item["text"] for item in first["messages"]] == ["原提示", "开始"]
        snapshot = core.contexts.configuration(run.agent_id, target.branch_id)
        if failure:
            assert len(requests) == 2 and snapshot["pending_count"] == 2
            assert snapshot["configuration"]["model_endpoint"] == "first"
            assert _extra(core, target, "发出后").turn_id is None
            assert _extra(core, target, "工具等待中").turn_id is None
        else:
            assert result.reply.text == "完成" and "pending_count" not in snapshot
            assert revisions[-1] == ("second", None)
            final = requests[2]
            assert "tools" not in final and final["endpoint_revision"] == "second-r"
            assert final["configuration_node_id"] == snapshot["source_node_id"]
            assert final["messages"] == [
                {"role": "system", "text": "新提示"},
                {"role": "user", "text": "开始"},
                {"tool_call": call_wire(ToolCall("call", "echo", {}))},
                {"tool_result": {"call_id": "call", "value": "回声结果"}},
                {"role": "user", "text": "发出后"},
                {"role": "user", "text": "工具等待中"},
            ]
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("""SELECT i.iteration,i.checkpoint,a.request_id,a.status
            FROM model_attempts a JOIN model_iterations i USING(request_id)
            ORDER BY a.rowid""").fetchall()
        assert len(rows) == len(requests) and rows[0][2] == rows[1][2]
        for (_, raw, _, status), request in zip(rows, requests, strict=True):
            state = ExecutionCheckpoint.decode(raw)
            assert status == "replied"
            assert [input_wire(x) for x in state.inputs] == request["messages"]
            assert state.endpoint_revision == request["endpoint_revision"]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        if not failure:
            assert rows[-1][2] != rows[0][2]
            assert db.execute(
                "SELECT count(adopted_node_id) FROM branch_configuration_updates"
            ).fetchone() == (2,)


@pytest.mark.parametrize("when", ["prepared", "dispatched", "answered"])
async def test_paused_attempt_uses_frozen_request_after_restart(tmp_path, when):
    path = tmp_path / "core.db"
    sent = []

    class Model:
        supports_conversation = True

        async def step(self, inputs, tools):
            sent.append([m.text for m in inputs])
            if len(sent) == 1 and when == "dispatched":
                _control(core, claim, "hard")
                signal.hard_pause()
                await asyncio.sleep(0)
            if len(sent) == 1 and when == "answered":
                _control(core, claim, "soft")
            return "首轮完成" if inputs[-1].text == "取输入前" else "下一轮完成"

    with _session(path) as (core, target, run):
        claim = core.messages.claim(run)
        _extra(core, target, "取输入前")
        _queue(core, target, "pre", system_prompt="固定版")
        signal = TurnSignal()
        if when == "prepared":
            asyncio.get_running_loop().call_soon(_control, core, claim, "soft")
        result = await core.run_claim(claim, Model(), signal)
        assert result.delivery.state == "paused"
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT status FROM model_attempts").fetchone() == (
                {"prepared": "prepared", "dispatched": "interrupted", "answered": "replied"}[when],
            )
        _extra(core, target, "暂停后")
        _queue(core, target, "later", system_prompt="新版")
    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)):
        run = core.agents.attach_run(target.agent_id, "restart")
        _control(core, claim, "resume")
        resumed = core.messages.claim(run)
        finished = await core.run_claim(resumed, Model(), TurnSignal())
        assert finished.reply.text == "首轮完成"
        assert sent == [["固定版", "开始", "取输入前"]] * (2 if when == "dispatched" else 1)
        assert _extra(core, target, "暂停后").turn_id is None
        _extra(core, target, "结算后")
        _queue(core, target, "newest", system_prompt="最终版")
        assert (await core.run_next(run, Model())).reply.text == "下一轮完成"
        assert sent[-1] == ["最终版", "开始", "取输入前", "首轮完成", "暂停后", "结算后"]
        assert core.messages.claim(run) is None
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM model_iterations").fetchone() == (2,)
        assert db.execute("SELECT count(DISTINCT request_id) FROM model_attempts").fetchone() == (
            2,
        )
        assert db.execute("SELECT count(*) FROM delivery_consumptions").fetchone() == (4,)


async def test_version_conflict_fork_and_cutoff_during_preflight(tmp_path):
    path = tmp_path / "core.db"

    class Model:
        supports_conversation = True

        def measure_input(self, inputs, tools, call_id):
            assert [m.text for m in inputs] == ["候选", "开始"]
            _extra(core, target, "迟到")
            _queue(core, target, "late", system_prompt="下一轮")
            return ModelInputBudget(10, 100)

        async def step(self, inputs, tools):
            assert [m.text for m in inputs] == ["候选", "开始"]
            return "完成"

    with _session(path) as (core, target, run):
        claim = core.messages.claim(run)
        scope = run.agent_id, target.branch_id
        queued = _queue(core, target, "queued", system_prompt="候选")
        head = queued["head_node_id"]
        with pytest.raises(CoreError) as conflict:
            core.contexts.configure(*scope, head, queued["configuration"], "stale")
        assert conflict.value.code == "BRANCH_CONFIGURATION_CONFLICT"
        branch, _ = core.contexts.fork(*scope, head, "副本", "fork")
        fork = core.contexts.configuration(run.agent_id, branch["branch_id"])
        assert "pending_count" not in fork and fork["configuration"]["system_prompt"] == "原提示"
        assert (await core.run_claim(claim, Model(), TurnSignal())).reply.text == "完成"
        actual = core.contexts.configuration(*scope)
        assert actual["configuration"]["system_prompt"] == "候选"
        assert actual["pending_configuration"]["system_prompt"] == "下一轮"
        assert _extra(core, target, "迟到").turn_id is None
    with closing(sqlite3.connect(path)) as db:
        base, node, cutoff, version, ids = (
            db.execute("""SELECT base_node_id,state_node_id,delivery_cutoff,
                 configuration_cutoff,delivery_ids FROM model_iterations""").fetchone()
        )
        assert base == head and node == actual["source_node_id"] and version == 1
        assert cutoff == claim.turn.delivery.sequence and json.loads(ids) == [
            claim.turn.delivery.delivery_id
        ]


async def test_preparation_failure_leaves_updates_and_supplement_after_reopen(tmp_path):
    path = tmp_path / "core.db"

    class Model:
        supports_conversation = True

        async def prepare(self, revision):
            raise ModelError("MODEL_CONFIGURATION_UNAVAILABLE")

    with _session(path) as (core, target, run):
        claim = core.messages.claim(run)
        _queue(core, target, "bad", model_endpoint="broken")
        more = _extra(core, target, "补充")
        failed = await core.run_claim(claim, Model(), TurnSignal())
        assert failed.delivery.error == "MODEL_CONFIGURATION_UNAVAILABLE"
    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)):
        run = core.agents.attach_run(target.agent_id, "again")
        assert core.contexts.configuration(target.agent_id, target.branch_id)["pending_count"] == 1
        assert _extra(core, target, "补充").turn_id is None
        _queue(core, target, "repair", model_endpoint="healthy")

        class Fixed:
            supports_conversation = True

            async def step(self, inputs, tools):
                assert inputs[-1].text == "补充"
                return "修复"

        turn = await core.run_next(run, Fixed())
        assert turn.delivery.delivery_id == more.delivery.delivery_id and turn.reply.text == "修复"
        assert core.messages.claim(run) is None
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM model_attempts").fetchone() == (1,)


@pytest.mark.parametrize("failure", ["shared", "revoked", "rollback"])
async def test_recheck_before_commit_preserves_queued_work(tmp_path, monkeypatch, failure):
    path = tmp_path / "core.db"

    async def echo(_run, _args):
        pytest.fail("失败前不应执行工具")

    class Model:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        def measure_input(self, inputs, tools, call_id):
            assert tools == (binding,)
            if failure == "revoked":
                core.abilities.revoke(run.agent_id, ECHO)
            return ModelInputBudget(10, 100)

        async def step(self, inputs, tools):
            pytest.fail("未通过准入或事务回滚后不能派发")

    with _session(path) as (core, target, run):
        claim = core.messages.claim(run, slots=2, allow_shared=failure == "shared")
        assert claim.turn.delivery.exclusive == (failure != "shared")
        binding = _tools(core, run.agent_id, echo)
        _extra(core, target, "尚未消费")
        queued = _queue(
            core,
            target,
            "new",
            tool_mode="override",
            abilities=[asdict(ECHO)],
            bindings=[{"name": "echo", "ref": asdict(ECHO)}],
        )
        if failure == "rollback":
            original = core.action_chains.step

            def reject(*args, **kwargs):
                original(*args, **kwargs)
                raise CoreError("WRITE_CONFLICT", "模拟待发请求写入失败")

            monkeypatch.setattr(core.action_chains, "step", reject)
        failed = await core.run_claim(claim, Model(), TurnSignal())
        assert (
            failed.delivery.error
            == {
                "revoked": "ABILITY_DENIED",
                "shared": "TURN_ADMISSION_UNAVAILABLE",
                "rollback": "WRITE_CONFLICT",
            }[failure]
        )
        current = core.contexts.configuration_snapshot(run.agent_id, target.branch_id)
        assert current == queued and _extra(core, target, "尚未消费").turn_id is None
        assert not any(
            e.kind == "model_requested" for e in core.action_chains.events.history(run.agent_id)
        )
    with closing(sqlite3.connect(path)) as db:
        for table in ("model_iterations", "model_attempts"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM delivery_consumptions").fetchone() == (1,)
        assert db.execute("SELECT iteration FROM turn_tool_snapshots").fetchall() == [(-1,)]


async def test_confirmed_large_reply_keeps_original_transport_limit_on_resume(tmp_path):
    text = "原答复" * 6000

    class Model:
        supports_conversation = supports_large_reply = True

        async def step(self, inputs, tools):
            _control(core, claim, "soft")
            return text

    with _session(tmp_path / "core.db") as (core, target, run):
        claim = core.messages.claim(run)
        model = Model()
        assert (await core.run_claim(claim, model, TurnSignal())).delivery.state == "paused"
        _queue(core, target, "after", system_prompt="待采用")
        _control(core, claim, "resume")
        model.supports_large_reply = False
        resumed = core.messages.claim(run)
        assert (await core.run_claim(resumed, model, TurnSignal())).reply.text == text
        assert core.messages.claim(run) is None
        assert (
            core.contexts.configuration_snapshot(run.agent_id, target.branch_id)["pending_count"]
            == 1
        )
