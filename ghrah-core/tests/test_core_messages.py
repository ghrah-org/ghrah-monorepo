import sqlite3
from contextlib import closing

import pytest
from ghrah_core import open_core
from ghrah_core.agent_directory import AgentTemplate
from ghrah_core.errors import CoreError
from ghrah_core.message_records import DeliveryState, MessageKind
from ghrah_core.messages import Submission


def test_directed_messages_keep_per_agent_fifo_and_correlate_offline_replies(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        a = core.agents.create("甲", "worker")
        b = core.agents.create("乙", "worker")
        (a_session,) = core.agents.sessions(a.agent_id)
        (b_session,) = core.agents.sessions(b.agent_id)
        second_session = core.agents.create_session(b.agent_id, "工作")
        run_a = core.agents.attach_run(a.agent_id, "run-a")
        run_b = core.agents.attach_run(b.agent_id, "run-b")

        source = core.messages.default_target(a.agent_id, a_session.session_id)
        destination = core.messages.default_target(b.agent_id, b_session.session_id)
        secondary = core.messages.default_target(b.agent_id, second_session.session_id)
        incoming = core.messages.accept_external("room", source, Submission("one", "外部请求"))
        claim_a = core.messages.claim(run_a)
        first = core.messages.send_from(claim_a, (destination,), Submission("one", "问题"))
        repeated = core.messages.send_from(claim_a, (destination,), Submission("one", "问题"))
        assert not repeated.created and repeated.turns == first.turns
        with pytest.raises(CoreError) as retired:
            core.messages.send(
                run_a,
                a_session.session_id,
                b.agent_id,
                b_session.session_id,
                Submission("new-via-session", "旧入口"),
            )
        assert retired.value.code == "TARGET_READ_ONLY"
        with pytest.raises(CoreError) as conflict:
            core.messages.send_from(claim_a, (secondary,), Submission("one", "问题"))
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        with pytest.raises(CoreError, match="会话不存在"):
            core.messages.mailbox(a.agent_id, b_session.session_id)
        notice = core.messages.send_from(
            claim_a,
            (secondary,),
            Submission("two", "通知"),
            kind=MessageKind.NOTIFICATION,
        )
        (first_turn,) = first.turns
        (notice_turn,) = notice.turns
        claim_b = core.messages.claim(run_b)
        assert claim_b.turn.turn_id == first_turn.turn_id
        assert core.messages.claim(run_b) is None
        assert claim_a.turn.turn_id == incoming.turn.turn_id
        core.messages.complete(claim_a, "答复外部")
        completed = core.messages.complete(claim_b, "来自乙")
        assert completed.reply.kind == MessageKind.RESPONSE
        assert completed.reply.reply_to == first_turn.message.message_id
        second_claim = core.messages.claim(run_b)
        assert second_claim.turn.turn_id == notice_turn.turn_id
        assert core.messages.context(second_claim) == ()
        assert core.messages.complete(second_claim).reply is None
        assert core.messages.abort(b.agent_id, first_turn.turn_id) == completed

        core.agents.detach_run(run_b)
        assert core.messages.mailbox(b.agent_id, b_session.session_id) == (completed,)
        assert [turn.turn_id for turn in core.messages.sent(a.agent_id, a_session.session_id)] == [
            first_turn.turn_id,
            notice_turn.turn_id,
        ]
        assert (
            core.messages.sent(a.agent_id, a_session.session_id, limit=1)[0].reply.text == "来自乙"
        )
        assert (
            core.messages.sent(a.agent_id, a_session.session_id, after=completed.delivery.sequence)[
                0
            ].turn_id
            == notice_turn.turn_id
        )


def test_aborted_or_retired_claim_cannot_settle_and_pending_work_survives(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("甲", "worker")
        (session,) = core.agents.sessions(agent.agent_id)
        run = core.agents.attach_run(agent.agent_id, "original")
        for key in ("aborted", "interrupted", "pending"):
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id, session.session_id),
                Submission(key, "内容"),
            )
        aborted = core.messages.claim(run)
        assert core.messages.abort(agent.agent_id, aborted.turn.turn_id).delivery.error == (
            "TURN_ABORTED"
        )
        with pytest.raises(CoreError) as stale:
            core.messages.complete(aborted, "迟到")
        assert stale.value.code == "STALE_DELIVERY"
        interrupted = core.messages.claim(run)
    with open_core(database) as core:
        run_again = core.agents.attach_run(agent.agent_id, "replacement")
        with pytest.raises(CoreError) as stale:
            core.messages.complete(interrupted, "仍然迟到")
        assert stale.value.code == "STALE_AGENT_RUN"
        recovered = core.messages.mailbox(agent.agent_id, session.session_id)
        assert [turn.delivery.state for turn in recovered] == [
            DeliveryState.INTERRUPTED,
            DeliveryState.INTERRUPTED,
            DeliveryState.PENDING,
        ]
        assert recovered[1].delivery.error == "TURN_INTERRUPTED"
        assert core.messages.claim(run_again).turn.message.client_request_id == "pending"


def test_acceptance_and_reply_roll_back_on_failed_related_write(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("甲", "worker")
        (session,) = core.agents.sessions(agent.agent_id)
        run = core.agents.attach_run(agent.agent_id, "run")
        with closing(sqlite3.connect(database)) as writer:
            writer.execute("""
                CREATE TRIGGER reject_delivery BEFORE INSERT ON deliveries
                BEGIN SELECT RAISE(ABORT, 'no acceptance'); END
            """)
            with pytest.raises(sqlite3.IntegrityError, match="no acceptance"):
                core.messages.accept_external(
                    "room",
                    core.messages.default_target(agent.agent_id, session.session_id),
                    Submission("one", "问题"),
                )
            assert writer.execute("SELECT count(*) FROM messages").fetchone() == (0,)
            writer.execute("DROP TRIGGER reject_delivery")
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id, session.session_id),
                Submission("one", "问题"),
            )
            claim = core.messages.claim(run)
            writer.execute("""
                CREATE TRIGGER reject_completion BEFORE UPDATE OF state ON deliveries
                WHEN NEW.state = 'completed' BEGIN SELECT RAISE(ABORT, 'no reply'); END
            """)
            with pytest.raises(sqlite3.IntegrityError, match="no reply"):
                core.messages.complete(claim, "回复")
            assert writer.execute(
                "SELECT count(*) FROM messages WHERE kind = 'response'"
            ).fetchone() == (0,)
            assert core.messages.turn(agent.agent_id, claim.turn.turn_id).delivery.state == (
                DeliveryState.PROCESSING
            )
            writer.execute("DROP TRIGGER reject_completion")
        assert core.messages.complete(claim, "重新提交").reply.text == "重新提交"
