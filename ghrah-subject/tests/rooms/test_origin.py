"""已确认投递可只读定位，确认写入只信原地址和完整回执。"""

from dataclasses import replace

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.bootstrap.rooms import dispatch_commands
from ghrah_subject.entity.common import StorageError, SubjectError
from ghrah_subject.entity.room_dispatch import Address
from ghrah_subject.service.room_dispatch.commands import RoomDispatchCommands
from ghrah_subject.storage import open_database

from .conftest import Sample
from .host import BROWSER, SubjectHarness


def _reserve(commands: RoomDispatchCommands, sample: Sample, request: str) -> None:
    with commands.writer.transaction() as tx:
        tx.reserve(
            Address(
                **sample.target, client_request_id=request, branch_id=sample.branch, explicit=False
            )
        )


def _record(
    commands: RoomDispatchCommands, sample: Sample, key: str, message: str, delivery: dict
) -> None:
    address = Address(
        **sample.target, client_request_id=key, branch_id=sample.branch, explicit=False
    )
    commands.record(address, message, delivery["delivery_id"], delivery.get("turn_id"))


def _delivery(sample: Sample) -> dict:
    return dict(agent_id=sample.agent, branch_id=sample.branch, delivery_id="d" * 32)


def test_first_turn_lookup_on_read_only_connection(sample: Sample) -> None:
    """首次、重复、重启后定位均零写入，只有预留时不能授权控制。"""
    delivery = _delivery(sample)
    with open_database(sample.path) as db:
        commands = dispatch_commands(db)
        for key in ("reserved", "confirmed"):
            _reserve(commands, sample, key)
        _record(commands, sample, "confirmed", "c" * 32, delivery)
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
        commands = dispatch_commands(db)
        origins = room_queries(db).origins
        delivery = _delivery(sample)
        _reserve(commands, sample, "saved")
        _reserve(commands, sample, "reserved")
        _record(commands, sample, "saved", "c" * 32, delivery)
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
            _record(commands, sample, "saved", "c" * 32, {**delivery, "turn_id": "3" * 32})
        _record(commands, sample, "saved", "c" * 32, {**delivery, "turn_id": "2" * 32})
        assert db.total_changes == before + 1
        assert (
            origins.lookup(sample.project, sample.agent, {**delivery, "turn_id": "3" * 32}) is None
        )
        other = {**delivery, "delivery_id": "a" * 32, "turn_id": "2" * 32}
        _record(commands, sample, "reserved", "b" * 32, other)
        assert origins.lookup(sample.project, sample.agent, other) == sample.room
        assert (
            db.execute("SELECT COUNT(*) FROM room_turns WHERE turn_id=?", ("2" * 32,)).fetchone()[0]
            == 2
        )
        assert not db.in_transaction


def test_receipt_and_confirmation_roll_back_together(sample: Sample) -> None:
    """写入轮次失败时不能单独留下投递回执。"""
    with open_database(sample.path) as db:
        commands = dispatch_commands(db)
        _reserve(commands, sample, "request")
        db.execute("""CREATE TRIGGER fail_confirm BEFORE UPDATE OF turn_id ON room_turns
                       BEGIN SELECT RAISE(ABORT,'confirmation failed'); END""")
        delivery = {**_delivery(sample), "turn_id": "e" * 32}
        with pytest.raises(StorageError, match="投递事务"):
            _record(commands, sample, "request", "c" * 32, delivery)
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
        original = host.messages.invoke
        deliveries = []

        def mismatch(action, args):
            assert action == "room_message_append"
            result = original(action, args)
            deliveries.extend(result.value["deliveries"])
            result.value["client_request_id"] = "wrong"
            return result

        with monkeypatch.context() as patch:
            patch.setattr(host.messages, "invoke", mismatch)
            with pytest.raises(ProviderFault) as error:
                await host.invoke(BROWSER, "room_chat_send", args)
            assert (error.value.code, error.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        assert host.rows("SELECT message_id,delivery_id,turn_id FROM room_turns") == [
            (None, None, None)
        ]
        result = await host.request("room_chat_send", args, calls=["room_message_append"])
        assert result["created"] is False and result["deliveries"] == deliveries
        assert host.rows("SELECT delivery_id FROM room_turns") == [(deliveries[0]["delivery_id"],)]
