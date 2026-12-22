import sqlite3
from contextlib import closing

import pytest
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.chat.content import ContentBlock
from ghrah.legacy.communication.records import BranchTarget, DeliveryState, MessageKind, RoomAddress
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import Core, open_core
from ghrah.legacy.errors import CoreError


def _target(core: Core, name: str) -> BranchTarget:
    agent = core.agents.create(name, "worker")
    return core.messages.default_target(agent.agent_id)


def test_shared_input_keeps_independent_reply_and_context_after_restart(tmp_path):
    database = tmp_path / "core.sqlite3"
    submission = Submission("shared", "同一条输入")
    room = RoomAddress("project", "room")
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        a, b = targets = (_target(core, "甲"), _target(core, "乙"))
        receipt = core.messages.accept_external_many("viewer", targets, submission, room=room)
        left, right = receipt.deliveries
        assert receipt.created and left.message == right.message
        assert left.message.room == room
        assert left.delivery.delivery_id != right.delivery.delivery_id
        assert left.turn_id is right.turn_id is None
        with closing(sqlite3.connect(database)) as reader:
            assert reader.execute("SELECT count(*) FROM messages").fetchone() == (1,)
        run_a = core.agents.attach_run(a.agent_id, "run-a")
        run_b = core.agents.attach_run(b.agent_id, "run-b")
        claim_a = core.messages.claim(run_a)
        assert core.messages.delivery(b.agent_id, right.delivery.delivery_id) == right
        claim_b = core.messages.claim(run_b)
        left = core.messages.delivery(a.agent_id, left.delivery.delivery_id)
        right = core.messages.delivery(b.agent_id, right.delivery.delivery_id)
        assert left.turn_id != right.turn_id
        assert claim_a.turn == core.messages.turn(a.agent_id, left.turn_id)
        assert claim_b.turn == core.messages.turn(b.agent_id, right.turn_id)
        settled_b = core.messages.complete(claim_b, "乙的回复")
        assert core.messages.turn(a.agent_id, left.turn_id).reply is None
        settled_a = core.messages.complete(claim_a, "甲的回复")
        assert settled_a.reply.message_id != settled_b.reply.message_id
        assert settled_a.reply.reply_to == settled_b.reply.reply_to == left.message.message_id
        with pytest.raises(CoreError, match="轮次不存在"):
            core.messages.turn(a.agent_id, right.turn_id)
        core.messages.accept_external_many("viewer", targets, Submission("next", "继续"), room=room)
    with open_core(database) as core:
        replay = core.messages.accept_external_many("viewer", targets, submission, room=room)
        assert not replay.created and replay.deliveries == (settled_a, settled_b)
        for target, expected in ((a, "甲的回复"), (b, "乙的回复")):
            run = core.agents.attach_run(target.agent_id, f"restored-{target.agent_id}")
            claim = core.messages.claim(run)
            assert claim.turn.message.client_request_id == "next"
            assert [message.text for message in core.messages.context(claim)] == [
                "同一条输入",
                expected,
            ]


def test_replay_conflicts_for_changed_scope_recipients_order_or_text(tmp_path):
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core:
        a = _target(core, "甲")
        b = _target(core, "乙")
        c = _target(core, "丙")
        room = RoomAddress("project", "room")
        payload = Submission("same-key", "问题")
        first = core.messages.accept_external_many("viewer", (a, b), payload, room=room)
        for targets, request, scope in (
            ((b, a), payload, room),
            ((a,), payload, room),
            ((a, c), payload, room),
            ((a, b), Submission("same-key", "不同文本"), room),
            ((a, b), payload, RoomAddress("project", "other")),
            ((a, b), payload, None),
        ):
            with pytest.raises(CoreError) as conflict:
                core.messages.accept_external_many("viewer", targets, request, room=scope)
            assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        for invalid in ((), (a, a)):
            with pytest.raises(CoreError) as error:
                core.messages.accept_external_many("viewer", invalid, payload, room=room)
            assert error.value.code == "INVALID_ARGUMENT"
        replay = core.messages.accept_external_many("viewer", [a, b], payload, room=room)
        assert not replay.created and replay.deliveries == first.deliveries


def test_failed_second_delivery_rolls_back_message_and_first_turn(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        targets = (_target(core, "甲"), _target(core, "乙"))
        request = Submission("atomic", "全部受理")
        with closing(sqlite3.connect(database)) as writer:
            writer.execute("""
                CREATE TRIGGER reject_second_delivery BEFORE INSERT ON deliveries
                WHEN EXISTS (SELECT 1 FROM deliveries WHERE message_id = NEW.message_id)
                BEGIN SELECT RAISE(ABORT, 'second delivery rejected'); END
            """)
            with pytest.raises(sqlite3.IntegrityError, match="second delivery rejected"):
                core.messages.accept_external_many("viewer", targets, request)
            for table in ("messages", "deliveries", "turns"):
                assert writer.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
            writer.execute("DROP TRIGGER reject_second_delivery")
        receipt = core.messages.accept_external_many("viewer", targets, request)
        assert receipt.created and len(receipt.deliveries) == 2


def test_agent_batch_notifications_appear_in_sent_order_without_replies(tmp_path):
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core:
        source, a, b = (_target(core, name) for name in ("发送者", "甲", "乙"))
        run = core.agents.attach_run(source.agent_id, "sender-run")
        core.messages.accept_external("viewer", source, Submission("source", "派送"))
        claim = core.messages.claim(run)
        request = Submission("notice", "通知")
        batch = core.messages.send_from(claim, (a, b), request, kind=MessageKind.NOTIFICATION)
        replay = core.messages.send_from(claim, (a, b), request, kind=MessageKind.NOTIFICATION)
        assert not replay.created and replay.deliveries == batch.deliveries
        for receiver in (a, b):
            active = core.agents.attach_run(receiver.agent_id, f"run-{receiver.agent_id}")
            completed = core.messages.complete(core.messages.claim(active))
            assert completed.delivery.state == DeliveryState.COMPLETED
            assert completed.reply is None
        sent = core.messages.sent(source)
        assert [turn.delivery.agent_id for turn in sent] == [a.agent_id, b.agent_id]
        assert len({turn.message.message_id for turn in sent}) == 1


def test_text_blocks_without_room_keep_original_shape_and_replay_after_restart(tmp_path):
    database = tmp_path / "core.sqlite3"
    blocks = (ContentBlock("text", "第一行"), ContentBlock("text", "第二行"))
    submission = Submission("scheduled", "第一行\n第二行", blocks)
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        targets = (_target(core, "甲"), _target(core, "乙"))
        for kind in ("image", "file"):
            mixed = Submission(
                "scheduled", submission.text, (*blocks, ContentBlock(kind, "a" * 32))
            )
            with pytest.raises(CoreError) as denied:
                core.messages.accept_external_many("timer", targets, mixed)
            assert denied.value.code == "INVALID_ARGUMENT"
        first = core.messages.accept_external_many("timer", targets, submission)
        assert first.created and len(first.deliveries) == 2
        assert all(
            turn.message.blocks == blocks and turn.message.room is None for turn in first.deliveries
        )
    with open_core(database) as core:
        replay = core.messages.accept_external_many("timer", targets, submission)
        assert not replay.created and replay.deliveries == first.deliveries
        other = Submission("scheduled", submission.text, (ContentBlock("text", submission.text),))
        with pytest.raises(CoreError) as conflict:
            core.messages.accept_external_many("timer", targets, other)
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"


def test_room_projection_failure_rolls_back_delivery_without_affecting_plain_messages(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        target = _target(core, "甲")
        request = Submission("same", "测试")
        with closing(sqlite3.connect(database)) as db:
            columns = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
            assert columns.isdisjoint({"project_id", "room_id", "room_explicit_target"})
            db.execute("""
                CREATE TRIGGER unavailable BEFORE INSERT ON room_message_links
                BEGIN SELECT RAISE(ABORT, 'link unavailable'); END
            """)
            with pytest.raises(sqlite3.IntegrityError, match="link unavailable"):
                core.messages.accept_external_many(
                    "viewer", (target,), request, room=RoomAddress("project", "room")
                )
            for table in ("messages", "deliveries", "turns"):
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
            plain = core.messages.accept_external("viewer", target, request)
            assert plain.created and plain.item.message.room is None
            assert db.execute("SELECT count(*) FROM room_message_links").fetchone() == (0,)
