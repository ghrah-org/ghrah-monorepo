"""同一批历史规则分别读取手写的内存事实与实际执行后的 SQLite 记录。"""

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, replace

import pytest
from ghrah.legacy.agents.entity.branch_configuration import (
    BranchConfiguration,
    ConfigurationSnapshot,
)
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.agent_state import Context, ContextEntry
from ghrah.legacy.agents.service.chain_records import ActionNode, AgentEvent
from ghrah.legacy.agents.service.history import HistoryQueries
from ghrah.legacy.agents.service.history.records import (
    Attempt,
    Consumption,
    IterationIndex,
    IterationInput,
    Progress,
    ToolCallFact,
)
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import (
    DeliveryRecord,
    DeliveryState,
    MessageKind,
    MessageRecord,
    TurnRecord,
)
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.action_chain_nodes import ActionNodes
from ghrah.legacy.persistence.history import SQLiteHistory
from test_history_storage import _Model
from test_iteration_inputs import _session


class _Memory:
    """单轮样本，分支在轮次完成后从同一回复派生。"""

    def __init__(self):
        self.log = []
        self.nodes = {}
        parent = None
        for p, kind in enumerate(
            (
                "branch_created",
                "root",
                "delivery_accepted",
                "turn_started",
                "message_adopted",
                "model_requested",
                "model_dispatched",
                "model_received",
                "model_replied",
                "turn_completed",
                "branch_created",
            ),
            1,
        ):
            node = {2: "root", 5: "input", 9: "output"}.get(p)
            event = AgentEvent(
                position=p,
                event_id=f"event-{p}",
                batch_id=str({2: 1, 5: 4}.get(p, p)),
                version=1,
                recorded_at="2026-12-16",
                agent_id="agent",
                branch_id="child" if p == 11 else "main",
                source_branch_id="main" if p == 11 else None,
                kind=kind,
                cause_id=None,
                base_node_id=parent,
                node_id=node,
                delivery_id="delivery" if 3 <= p <= 10 else None,
                turn_id="turn" if 4 <= p <= 10 else None,
                instance_id="run",
                execution_generation=1,
                call_id="call" if 6 <= p <= 9 else None,
                tool_name=None,
                error_code=None,
            )
            self.log.append(event)
            if node:
                self.nodes[node] = ActionNode(
                    len(self.nodes) + 1,
                    node,
                    "agent",
                    "main",
                    parent,
                    event.turn_id,
                    "run",
                    kind,
                    event.recorded_at,
                    event.call_id,
                    None,
                    None,
                    1,
                    event.event_id,
                )
                parent = node
        self.opened = 0
        self.active = False
        self.receipt = "完成"
        self.calls = ()

    @contextmanager
    def snapshot(self):
        assert not self.active
        self.opened += 1
        self.active = True
        try:
            yield self
        finally:
            self.active = False

    def latest(self, agent_id):
        return self.log[-1].position

    def ends_batch(self, agent_id, position):
        return position == len(self.log) or (
            0 < position < len(self.log)
            and self.log[position - 1].batch_id != self.log[position].batch_id
        )

    def events(self, agent_id, after, through, limit):
        return tuple(self.log[after:through][:limit])

    def head(self, agent_id, branch_id, through):
        for e in reversed(self.log[:through]):
            if e.branch_id == branch_id and (e.node_id or e.kind == "branch_created"):
                return e.node_id or e.base_node_id
        return None

    def prefix(self, agent_id, head, source):
        return self.nodes[head] if source == "main" else None

    def fork_cutoff(self, branch_id, source):
        return self.log[-1].position

    def position(self, event_id):
        return next(e.position for e in self.log if e.event_id == event_id)

    def turn(self, agent_id, turn_id):
        return TurnRecord(
            turn_id,
            MessageRecord("message", "viewer", False, "start", "开始", MessageKind.REQUEST),
            DeliveryRecord(1, "delivery", agent_id, "main", DeliveryState.COMPLETED, "run", None),
            None,
        )

    def started(self, turn_id, through):
        return through >= 4

    def terminal(self, agent_id, turn_id, through):
        return self.nodes["output"] if through >= 10 else None

    def includes(self, agent_id, head, node_id):
        return node_id in self.nodes and self.nodes[node_id].sequence <= self.nodes[head].sequence

    def node(self, agent_id, node_id):
        return self.nodes.get(node_id)

    def configuration(self, branch_id, agent_id, node_id):
        config = BranchConfiguration(
            model_endpoint="first",
            system_prompt="原提示",
            max_iterations=-1,
            communication_timeout=300.0,
            abilities=(),
            bindings=(),
            tool_mode="inherit",
        )
        return ConfigurationSnapshot(branch_id, node_id, "root", "default", config)

    def context(self, agent_id, node_id):
        entries = []
        for n in self.nodes.values():
            if n.turn_id and n.sequence <= self.nodes[node_id].sequence:
                msg = (
                    Message("user", "开始")
                    if n.kind == "message_adopted"
                    else Message("assistant", "完成")
                )
                entries.append(
                    ContextEntry(
                        n.node_id, n.event_id, n.kind, n.turn_id, n.sequence, n.call_id, message=msg
                    )
                )
        return Context(None, tuple(entries))

    def progress(self, turn_id, through):
        return (
            Progress("turn_completed", None, 1, 10)
            if through >= 10
            else Progress("turn_started", None, 1, 4)
        )

    def iterations(self, turn_id, through):
        return (IterationIndex(0, "request", "input", 1),) if through >= 6 else ()

    def consumptions(self, turn_id, through):
        return (
            Consumption(
                0,
                0,
                "delivery",
                "message",
                "task",
                "input",
                "event-5",
                None,
                None,
                None,
                None,
                None,
            ),
        )

    def waits(self, turn_id, through):
        return ()

    def tools(self, turn_id, through, step):
        return tuple(c for c in self.calls if step is None or c.model_step == step)

    def attempts(self, turn_id, iteration, through):
        if iteration != 0 or through < 6:
            return ()
        return (
            Attempt(
                "call",
                "run",
                1,
                6,
                7 if through >= 7 else None,
                None,
                8 if through >= 8 else None,
                9 if through >= 9 else None,
                "output" if through >= 9 else None,
                None,
                self.receipt if through >= 8 else None,
            ),
        )

    def inputs(self, turn_id, iteration):
        return IterationInput(
            "request",
            "input",
            "input",
            ExecutionCheckpoint([Message("system", "原提示"), Message("user", "开始")]),
            False,
            1,
            0,
            ("delivery",),
            "root",
            TurnToolPolicy(
                mode="inherit", endpoint="first", exclusive=True, reason="host_admission"
            ),
        )


@pytest.fixture(params=("memory", "sqlite"))
async def sample(request, tmp_path):
    if request.param == "memory":
        yield HistoryQueries(_Memory()), {"agent_id": "agent", "branch_id": "main"}, "turn", "child"
        return
    with _session(tmp_path / "core.db") as (core, target, run):
        result = await core.run_next(run, _Model())
        main = asdict(target)
        head = core.history.state(**main)["head_node_id"]
        child, _ = core.contexts.fork(target.agent_id, target.branch_id, head, "派生", "fork")
        yield core.history, main, result.turn_id, child["branch_id"]


def test_same_history_across_sources(sample):
    history, main, turn_id, child = sample
    agent = main["agent_id"]
    first = history.events(agent_id=agent, limit=1)
    end = first["through"]
    rest = history.events(agent_id=agent, after=first["next_after"], through=end)
    events = first["events"] + rest["events"]
    positions = {e["kind"]: e["position"] for e in events}
    assert rest["next_after"] is None and events[-1]["position"] == end
    assert events[0]["batch_id"] == events[1]["batch_id"]
    branch = {"agent_id": agent, "branch_id": child, "through": end}
    child_state = history.state(**branch)
    assert child_state["state"]["assembly"]["system_prompt"] == "原提示"
    assert child_state["node"] == history.state(**main)["node"]
    earlier = history.state(**main, through=positions["message_adopted"])
    assert earlier["node"]["kind"] == "message_adopted"
    assert len(earlier["state"]["context"]["entries"]) == 1
    assert (
        history.turn(**main, turn_id=turn_id, through=positions["model_requested"])["state"]
        == "processing"
    )
    final = history.turn(**branch, turn_id=turn_id)
    assert not final["clipped"] and final["state"] == "completed"
    assert final["source_branch_id"] == main["branch_id"]
    for kind, status in (
        ("model_requested", "prepared"),
        ("model_dispatched", "dispatched"),
        ("model_received", "received"),
        ("model_replied", "resolved"),
    ):
        item = history.iteration(**main, turn_id=turn_id, iteration=0, through=positions[kind])
        assert item["inputs"][-1]["text"] == "开始"
        assert item["delivery_ids"] == [final["consumptions"][0]["delivery_id"]]
        assert item["request_id"] == final["iterations"][0]["request_id"]
        (attempt,) = item["attempts"]
        assert attempt["status"] == status
        assert attempt["receipt"] == ("完成" if status in ("received", "resolved") else None)
        assert item["adopted_call_id"] == (attempt["call_id"] if status == "resolved" else None)


def test_same_rejections_across_sources(sample):
    history, main, turn_id, child = sample
    agent = main["agent_id"]
    events = history.events(agent_id=agent)["events"]
    point = next(e["position"] for e in events if e["kind"] == "message_adopted")
    failures = (
        ("INVALID_ARGUMENT", history.events, dict(agent_id=agent, through=events[0]["position"])),
        ("INVALID_ARGUMENT", history.events, dict(agent_id=agent, limit=True)),
        ("INVALID_ARGUMENT", history.events, dict(agent_id=agent, after=point + 1, through=point)),
        ("BRANCH_NOT_FOUND", history.state, dict(agent_id=agent, branch_id=child, through=point)),
        (
            "NODE_NOT_FOUND",
            history.state,
            dict(main, node_id=history.state(**main)["head_node_id"], through=point),
        ),
        (
            "TURN_NOT_FOUND",
            history.turn,
            dict(main, turn_id=turn_id, through=events[1]["position"]),
        ),
        (
            "ITERATION_NOT_FOUND",
            history.iteration,
            dict(main, turn_id=turn_id, iteration=0, through=point),
        ),
        ("INVALID_ARGUMENT", history.iteration, dict(main, turn_id=turn_id, iteration=False)),
    )
    for code, query, args in failures:
        with pytest.raises(CoreError) as error:
            query(**args)
        assert error.value.code == code


def test_clipping_and_diagnostic_filter_leave_facts_untouched():
    source = _Memory()
    source.log[-1] = replace(source.log[-1], base_node_id="input")
    source.receipt = {"text": "完成", "diagnostic": "内部诊断"}
    source.calls = (
        ToolCallFact(
            model_step=1,
            position=0,
            decision_node_id="input",
            call_id="tool",
            tool_name="render",
            binding_id=None,
            tool_ref=None,
            target_ref=None,
            dispatched=5,
            generation=1,
            received=None,
            adopted=None,
            node_id=None,
            error_code=None,
            effect=None,
            result=None,
        ),
    )
    history = HistoryQueries(source)
    query = dict(agent_id="agent", turn_id="turn", iteration=0)
    result = history.iteration(**query, branch_id="main")
    assert result["attempts"][0]["receipt"] == {"text": "完成"}
    assert source.receipt["diagnostic"] == "内部诊断"
    assert result["tools"][0]["status"] == "dispatched"
    side = history.turn(agent_id="agent", branch_id="child", turn_id="turn")
    assert side["clipped"] and side["visible_through"] == 5
    assert side["tools"][0]["status"] == "clipped"
    assert source.opened == 2 and not source.active
    source.receipt = None
    with pytest.raises(CoreError) as missing:
        history.iteration(**query, branch_id="main")
    assert missing.value.code == "HISTORY_UNAVAILABLE"
    assert source.opened == 3 and not source.active


async def test_sqlite_snapshot_is_consistent_and_preserves_outer_transaction(tmp_path):
    path = tmp_path / "history.db"
    with (
        _session(path) as (core, target, run),
        closing(sqlite3.connect(path, isolation_level=None)) as db,
    ):
        db.row_factory = sqlite3.Row
        source = SQLiteHistory(db, ActionNodes(db))
        history = HistoryQueries(source)
        result = await core.run_next(run, _Model())
        agent = target.agent_id
        main = asdict(target)
        db.execute("PRAGMA query_only=ON")
        with source.snapshot() as reader:
            fixed = reader.latest(agent)
            core.contexts.create_branch(agent, "新分支", "later")
            assert reader.latest(agent) == fixed
            assert history.events(agent_id=agent)["through"] == fixed
        assert history.events(agent_id=agent)["through"] > fixed
        assert history.state(**main, through=fixed)["through"] == fixed
        history.turn(**main, turn_id=result.turn_id)
        history.iteration(**main, turn_id=result.turn_id, iteration=0)
        assert db.total_changes == 0
        db.execute("PRAGMA query_only=OFF")
        db.execute("CREATE TEMP TABLE marker(value INTEGER)")
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO marker VALUES(1)")
        history.state(**main)
        with pytest.raises(CoreError):
            history.events(agent_id=agent, limit=0)
        assert db.in_transaction and db.execute("SELECT value FROM marker").fetchone()[0] == 1
        db.rollback()
        assert not db.execute("SELECT * FROM marker").fetchall()
        db.execute("CREATE TEMP TABLE agent_events(other INTEGER)")
        with pytest.raises(CoreError) as unavailable:
            history.events(agent_id=agent)
        assert unavailable.value.code == "HISTORY_UNAVAILABLE"
        assert not db.in_transaction


@pytest.mark.parametrize("missing", ["turn_tool_snapshots", "model_receipts"])
async def test_missing_iteration_facts_only_affect_visible_requests(tmp_path, missing):
    path = tmp_path / "history.db"
    with (
        _session(path) as (core, target, run),
        closing(sqlite3.connect(path, isolation_level=None)) as db,
    ):
        db.row_factory = sqlite3.Row
        turn = await core.run_next(run, _Model())
        history = HistoryQueries(SQLiteHistory(db, ActionNodes(db)))
        query = dict(asdict(target), turn_id=turn.turn_id, iteration=0)
        events = history.events(agent_id=target.agent_id)["events"]
        before = next(e["position"] for e in events if e["kind"] == "message_adopted")
        # 只遮住当前读连接的表，原库仍有完整的请求和回执。
        db.execute(f"CREATE TEMP TABLE {missing} AS SELECT * FROM main.{missing} WHERE 0")
        with pytest.raises(CoreError) as hidden:
            history.iteration(**query, through=before)
        assert hidden.value.code == "ITERATION_NOT_FOUND"
        with pytest.raises(CoreError) as unavailable:
            history.iteration(**query)
        assert unavailable.value.code == "HISTORY_UNAVAILABLE"
        assert core.history.iteration(**query)["attempts"][0]["receipt"] == "完成"
