"""分支头争用、事务回滚及事件与状态历史的独立回读。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.agents.service.managed_tools import ManagedToolLedger
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.schema import initialize_database


def _claim(core):
    agent = core.agents.create("甲", "worker").agent_id
    target = core.messages.default_target(agent)
    run = core.agents.attach_run(agent, "runner")
    core.messages.accept_external("viewer", target, Submission("message", "开始"))
    return agent, target.branch_id, core.messages.claim(run)


def test_two_connections_compete_for_one_head_while_fork_advances(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, main, claim = _claim(core)
        chains = core.action_chains
        head = chains.head(claim.turn)
        fork, _ = core.contexts.fork(agent, main, head, "旁支", "fork")
        side = fork["branch_id"]
        origin = chains.events.history(agent)[-1]
        assert origin.kind == "branch_created" and origin.source_branch_id == main
        assert origin.node_id is None and origin.base_node_id == head
        assert chains.history(agent, main) == chains.history(agent, side)
        for call in ("first", "second"):
            assert chains.step(claim, "model_requested", call_id=call, expected_head=head) == head
        ready = Barrier(2)

        def writer(call):
            with closing(sqlite3.connect(path, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                initialize_database(db)
                ready.wait(timeout=5)
                try:
                    return ModelUsage(db).record_reply(ActionChains(db), claim, head, call, call)
                except CoreError as exc:
                    return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(writer, ("first", "second")))
        assert sorted(results) == ["BRANCH_HEAD_CONFLICT", chains.head(claim.turn)]
        winner = chains.history(agent, main)[0]
        assert (
            winner.parent_node_id == head
            and core.usage.reply_text(winner.node_id) == winner.call_id
        )
        before = chains.events.history(agent)
        for call in ("first", "second", "foreign"):
            with pytest.raises(CoreError) as rejected:
                core.usage.record_reply(chains, claim, winner.node_id, call, call)
            assert rejected.value.code in ("DUPLICATE_CALL", "STALE_DELIVERY")
        assert chains.events.history(agent) == before
        assert chains.head(claim.turn) == winner.node_id
        snapshot = core.contexts.configuration(agent, side)
        changed, _ = core.contexts.configure(
            agent, side, head, {**snapshot["configuration"], "system_prompt": "独立"}, "configure"
        )
        assert chains.node(agent, changed["head_node_id"]).parent_node_id == head
        assert chains.head(claim.turn) == winner.node_id
        core.contexts.update_branch(agent, side, name=None, expected_name=None, archive=True)
        archived = chains.events.history(agent)[-1]
        assert (
            archived.kind == "branch_archived" and archived.base_node_id == changed["head_node_id"]
        )
        assert chains.node(agent, head).kind == "message_adopted"


def test_failed_body_write_rolls_back_event_node_and_head(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, branch, claim = _claim(core)
        chains = core.action_chains
        head = chains.head(claim.turn)
        chains.step(claim, "model_requested", expected_head=head, call_id="request")
        before = chains.events.history(agent)
        with closing(sqlite3.connect(path)) as db:
            db.execute("""CREATE TRIGGER reject_body BEFORE INSERT ON action_model_replies
                          BEGIN SELECT RAISE(ABORT, 'body failure'); END""")
            with pytest.raises(sqlite3.IntegrityError, match="body failure"):
                core.usage.record_reply(chains, claim, head, "失败", "request")
            assert chains.history(agent, branch)[0].node_id == head
            assert chains.events.history(agent) == before
            db.execute("DROP TRIGGER reject_body")
        assert core.usage.record_reply(chains, claim, head, "成功", "request") != head


def test_fork_before_settlement_never_sees_later_outcome_on_same_head(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, main, claim = _claim(core)
        chains = core.action_chains
        turn = claim.turn
        head = chains.head(turn)
        chains.step(claim, "model_requested", expected_head=head, call_id="request")
        reply = core.usage.record_reply(chains, claim, head, "结果", "request")
        fork, _ = core.contexts.fork(agent, main, reply, "结算前", "early", checked=True)
        core.messages.complete(claim, "结果", expected_head=reply)
        assert chains.head(turn) == reply
        later, _ = core.contexts.fork(agent, main, reply, "结算后", "late", terminal_only=True)
        assert core.archives.seal_branch(agent, main, "cold")
        core.agents.detach_run(claim.run)
        assert core.agents.retire(agent, finish=False)
        assert core.agents.retire(agent, finish=True)
        events = chains.events.history(agent)

    with open_core(path) as core:
        chains = core.action_chains
        assert chains.events.history(agent) == events
        node = chains.node(agent, reply)
        for branch, clipped in ((fork, True), (later, False)):
            target = BranchTarget(agent, branch["branch_id"])
            assert bool(chains.nodes.settlement(node, target.branch_id)) is not clipped
            assert (
                bool(core.messages.branch_turns(target, None, before=None, limit=10)) is not clipped
            )
            _, view = chains.inspection.turn(
                agent, target.branch_id, reply, turn.turn_id, None, None
            )
            assert view["clipped"] is clipped
            assert (view["steps"][-1]["kind"] == "turn_completed") is not clipped


def test_reverse_tool_receipts_and_paged_inspection_survive_sealing(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, main, claim = _claim(core)
        chains = core.action_chains
        head = chains.head(claim.turn)
        chains.step(claim, "model_requested", expected_head=head, call_id="model")
        head = core.usage.record_reply(chains, claim, head, "检查", "model")
        ledger = ManagedToolLedger(chains.nodes._db)
        calls = tuple(ToolCall(str(i), "read", {}) for i in range(5))
        ledger.plan(claim, 1, calls, (), None, decision_node_id=head)
        batch = ledger.batch(claim, 1)
        for item in batch:
            ledger.start(claim, item)
            chains.step(
                claim,
                "tool_requested",
                call_id=item.call.call_id,
                tool_name="read",
                expected_head=head,
            )
        for item in reversed(batch):
            ledger.finish(claim, item, item.call.call_id, None)
        assert chains.head(claim.turn) == head
        with pytest.raises(CoreError, match="登记调用"):
            chains.step(claim, "tool_returned", call_id="0", tool_name="wrong", expected_head=head)
        for item in batch:
            head = chains.step(
                claim,
                "tool_returned",
                call_id=item.call.call_id,
                tool_name="read",
                expected_head=head,
            )
        with pytest.raises(CoreError, match="已经提交"):
            chains.step(claim, "tool_returned", call_id="0", tool_name="read", expected_head=head)
        core.messages.fail(claim, "STOPPED", expected_head=head)
        events = [e for e in chains.events.history(agent) if e.turn_id == claim.turn.turn_id]
        assert [e.call_id for e in events if e.kind == "tool_received"] == ["4", "3", "2", "1", "0"]
        assert [e.call_id for e in events if e.kind == "tool_returned"] == ["0", "1", "2", "3", "4"]
        assert core.archives.seal_branch(agent, main, "cold")
    with open_core(path) as core:
        inspect = core.action_chains.inspection
        args = agent, main, head, claim.turn.turn_id, None
        _, recent = inspect.turn(*args, None)
        _, earlier = inspect.turn(*args, recent["next_before"])
        assert earlier["next_before"] is None
        steps = earlier["steps"] + recent["steps"]
        assert [s["event_id"] for s in steps] == [e.event_id for e in events]
        assert [s["output"] for s in steps if s["kind"] == "tool_returned"] == [
            '"0"',
            '"1"',
            '"2"',
            '"3"',
            '"4"',
        ]
        with pytest.raises(CoreError, match="游标"):
            inspect.turn(*args, head)


def test_failed_model_and_terminal_events_never_advance_head(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, main, claim = _claim(core)
        chains = core.action_chains
        head = chains.head(claim.turn)
        chains.step(claim, "model_requested", expected_head=head, call_id="fail")
        assert (
            chains.step(
                claim,
                "model_replied",
                expected_head=head,
                call_id="fail",
                error_code="MODEL_FAILED",
            )
            == head
        )
        core.messages.fail(claim, "MODEL_FAILED", expected_head=head, diagnostic="失败诊断")
        assert chains.history(agent, main)[0].node_id == head
        request, error, end = chains.events.history(agent)[-3:]
        assert error.cause_id == request.event_id and end.cause_id == error.event_id
        assert all(e.node_id is None and e.base_node_id == head for e in (request, error, end))
        assert chains.inspection.failure(chains.node(agent, head), main, 0)["text"] == "失败诊断"
        with closing(sqlite3.connect(path)) as db:
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                db.execute("UPDATE agent_events SET kind='root' WHERE event_id=?", (end.event_id,))
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                db.execute("DELETE FROM agent_events WHERE event_id=?", (end.event_id,))
