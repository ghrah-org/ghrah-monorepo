"""已确认投递可只读定位，确认写入只信原地址和完整回执。"""

import sqlite3
from dataclasses import replace

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.bootstrap.rooms import dispatch_commands
from ghrah_subject.entity.common import SubjectError
from ghrah_subject.rooms import Rooms
from ghrah_subject.storage import open_database

from .conftest import Sample
from .host import BROWSER, SubjectHarness


def _reserve(rooms: Rooms, sample: Sample, request: str) -> None:
    rooms.prepare_turn(
        request, sample.room, sample.agent, sample.branch, explicit=False, allow_new=True
    )


def _delivery(sample: Sample) -> dict:
    return dict(agent_id=sample.agent, branch_id=sample.branch, delivery_id="d" * 32)


def test_first_turn_lookup_on_read_only_connection(sample: Sample) -> None:
    """首次、重复、重启后定位均零写入，只有预留时不能授权控制。"""
    delivery = _delivery(sample)
    with open_database(sample.path) as db:
        rooms = Rooms(db)
        for key in ("reserved", "confirmed"):
            _reserve(rooms, sample, key)
        rooms.record_turn("confirmed", "c" * 32, delivery, **sample.scope)
    with open_database(sample.path) as db:
        origins = room_queries(db).origins
        db.execute("PRAGMA query_only=ON")
        before = db.total_changes
        assert origins.lookup(sample.project, sample.agent, delivery) is None
        turn = {**delivery, **sample.scope, "message_id": "c" * 32, "turn_id": "e" * 32}
        for _ in range(2):
            assert (
                origins.lookup(sample.project, sample.agent, turn, room_id=sample.room)
                == sample.room
            )
            origins.require_control(sample.project, sample.room, sample.agent, turn)
        for key in ("agent_id", "room_id", "project_id", "message_id", "branch_id", "delivery_id"):
            bad = {**turn, key: "f" * 32}
            assert origins.lookup(sample.project, sample.agent, bad) is None
            with pytest.raises(SubjectError, match="没有指定分支"):
                origins.require_control(sample.project, sample.room, sample.agent, bad)
        assert origins.lookup(sample.project, sample.agent, turn, room_id=sample.other) is None
        assert origins.lookup(sample.foreign, sample.agent, turn) is None
        assert db.total_changes == before and not db.in_transaction
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT client_request_id,message_id,delivery_id,turn_id "
                "FROM room_turns ORDER BY client_request_id"
            )
        ] == [("confirmed", "c" * 32, "d" * 32, None), ("reserved", None, None, None)]


def test_confirm_checks_original_address_and_replays_without_update(sample: Sample) -> None:
    """拒绝错室和过期快照，允许相同轮次的多个独立投递。"""
    with open_database(sample.path) as db:
        rooms = Rooms(db)
        commands = dispatch_commands(db)
        origins = room_queries(db).origins
        delivery = _delivery(sample)
        _reserve(rooms, sample, "saved")
        _reserve(rooms, sample, "reserved")
        rooms.record_turn("saved", "c" * 32, delivery, **sample.scope)
        original = origins.reader.origin(delivery["delivery_id"])
        assert original and original.turn_id is None
        before = db.total_changes
        for key in ("project_id", "room_id", "agent_id", "branch_id", "message_id", "delivery_id"):
            with pytest.raises(SubjectError) as error:
                commands.confirm(replace(original, **{key: "1" * 32}), "2" * 32)
            assert error.value.code == "IDEMPOTENCY_CONFLICT"
        assert db.total_changes == before
        assert commands.confirm(original, "2" * 32)
        assert not commands.confirm(original, "2" * 32)
        with pytest.raises(SubjectError):
            commands.confirm(original, "3" * 32)
        with pytest.raises(SubjectError):
            rooms.record_turn("saved", "c" * 32, {**delivery, "turn_id": "3" * 32}, **sample.scope)
        rooms.record_turn("saved", "c" * 32, {**delivery, "turn_id": "2" * 32}, **sample.scope)
        assert db.total_changes == before + 1
        assert (
            origins.lookup(sample.project, sample.agent, {**delivery, "turn_id": "3" * 32}) is None
        )
        other = {**delivery, "delivery_id": "a" * 32, "turn_id": "2" * 32}
        rooms.record_turn("reserved", "b" * 32, other, **sample.scope)
        assert origins.lookup(sample.project, sample.agent, other) == sample.room
        assert (
            db.execute("SELECT COUNT(*) FROM room_turns WHERE turn_id=?", ("2" * 32,)).fetchone()[0]
            == 2
        )
        assert not db.in_transaction


def test_receipt_and_confirmation_roll_back_together(sample: Sample) -> None:
    """写入轮次失败时不能单独留下投递回执。"""
    with open_database(sample.path) as db:
        rooms = Rooms(db)
        _reserve(rooms, sample, "request")
        db.execute("""CREATE TRIGGER fail_confirm BEFORE UPDATE OF turn_id ON room_turns
                       BEGIN SELECT RAISE(ABORT,'confirmation failed'); END""")
        delivery = {**_delivery(sample), "turn_id": "e" * 32}
        with pytest.raises(sqlite3.IntegrityError, match="confirmation failed"):
            rooms.record_turn("request", "c" * 32, delivery, **sample.scope)
        assert not db.in_transaction
    with open_database(sample.path) as db:
        assert tuple(
            db.execute("SELECT message_id,delivery_id,turn_id FROM room_turns").fetchone()
        ) == (None, None, None)
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert (
            db.execute("PRAGMA user_version").fetchone()[0] == 15
            and not db.execute("PRAGMA foreign_key_check").fetchall()
        )


async def test_mismatched_request_cannot_confirm_delivery(
    host: SubjectHarness, sample: Sample, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回包错号不绑定，原号重试核实同一投递。"""
    async with host.running():
        await host.join()
        args = {**sample.target, "client_request_id": "expected", "text": "确认投递"}
        original = host.messages.append
        deliveries = []

        def mismatch(**kwargs):
            result = original(**kwargs)
            deliveries.extend(result.value["deliveries"])
            result.value["client_request_id"] = "wrong"
            return result

        with monkeypatch.context() as patch:
            patch.setattr(host.messages, "append", mismatch)
            with pytest.raises(ProviderFault) as error:
                await host.invoke(BROWSER, "room_chat_send", args)
            assert (error.value.code, error.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        assert host.rows("SELECT message_id,delivery_id,turn_id FROM room_turns") == [
            (None, None, None)
        ]
        result = await host.request("room_chat_send", args, calls=["room_message_append"])
        assert result["created"] is False and result["deliveries"] == deliveries
        assert host.rows("SELECT delivery_id FROM room_turns") == [(deliveries[0]["delivery_id"],)]
