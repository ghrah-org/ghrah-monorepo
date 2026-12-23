"""单目标投递的事务、恢复和不可改址保证。"""

import asyncio
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import replace
from unittest.mock import Mock

import pytest
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.bootstrap import provider_host
from ghrah_subject.bootstrap.rooms import dispatch_commands
from ghrah_subject.entity.common import SubjectError
from ghrah_subject.entity.room_dispatch import (
    Address,
    Reservation,
    RoomChatSendInputDTO,
    SendReceipt,
)
from ghrah_subject.entity.room_members import Membership, MemberState
from ghrah_subject.service.room_dispatch.commands import RoomDispatchCommands
from ghrah_subject.storage import open_database

from .conftest import Sample
from .host import BROWSER, SubjectHarness

SEND = "room_chat_send"
APPEND = ["room_message_append"]
ROWS = "SELECT branch_id,message_id,delivery_id,turn_id FROM room_turns"


def _body(sample: Sample) -> dict:
    """所有重试使用同一请求号。"""
    return {**sample.target, "client_request_id": "original", "text": "请记录"}


@pytest.mark.parametrize("memory", [True, False])
def test_prior_address_and_eligibility(sample: Sample, memory: bool) -> None:
    """两种存储跑相同的优先级断言，复用请求不读取新默认地址。"""
    with open_database(sample.path) as db:
        request = RoomChatSendInputDTO(**_body(sample))
        original = Address(
            **sample.target, client_request_id="original", branch_id=sample.branch, explicit=False
        )
        tx = Mock()
        if memory:
            writer = Mock()
            writer.transaction.return_value = nullcontext(tx)
            commands = RoomDispatchCommands(writer)
            tx.prior.return_value = None
            tx.state.return_value = MemberState(
                False, False, 0, False, False, Membership(sample.branch, True)
            )
        else:
            commands = dispatch_commands(db)
            db.execute(
                "INSERT INTO room_members VALUES (?,?,?,1)",
                (sample.room, sample.agent, sample.branch),
            )
        assert commands.prepare(request) == Reservation(original, True, True)
        if memory:
            tx.reserve.assert_called_once_with(original)
            tx.prior.side_effect = lambda key: (
                (original, False) if key == original.client_request_id else None
            )
            tx.state.return_value = replace(
                tx.state.return_value, member=Membership("d" * 32, False)
            )
        else:
            db.execute("UPDATE room_members SET default_branch_id=?, active=0", ("d" * 32,))
        for change in (
            {"room_id": sample.other},
            {"project_id": sample.foreign},
            {"agent_id": sample.outsider},
            {"branch_id": sample.branch},
        ):
            with pytest.raises(SubjectError) as conflict:
                commands.prepare(replace(request, **change))
            assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        assert commands.prepare(request) == Reservation(original, False, False)
        with pytest.raises(SubjectError) as disabled:
            commands.prepare(replace(request, client_request_id="new"))
        assert disabled.value.code == "ROOM_READ_ONLY"
        assert not db.in_transaction


@pytest.mark.parametrize("point", ["reserved", "cancelled", "accepted", "saving", "confirmed"])
async def test_interruption_then_restart(
    host: SubjectHarness, sample: Sample, point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """仅在本地短事务之间等待远端，断开后重启按原分支取得同一投递。"""
    body = _body(sample)
    pending = [(sample.branch, None, None, None)]
    stored = []
    async with host.running():
        await host.join()

        def interrupt(
            handle: str, action: str, arguments: dict, *, deadline: float | None
        ) -> CallResult:
            """在远端调用点取得独立写锁，核对预留已提交。"""
            assert arguments["branch_id"] == sample.branch and arguments["allow_new"] is True
            assert host.rows(ROWS) == pending
            with closing(sqlite3.connect(sample.path, timeout=0)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE room_members SET default_branch_id=?", ("e" * 32,))
                if point == "saving":
                    db.execute("""CREATE TRIGGER reject BEFORE UPDATE OF message_id ON room_turns
                                  BEGIN SELECT RAISE(ABORT,'cannot save'); END""")
                db.commit()
            if point == "reserved":
                raise TimeoutError
            if point == "cancelled":
                raise asyncio.CancelledError
            result = host._invoke(handle, action, arguments, deadline=deadline)
            stored.append(result.value)
            if point == "accepted":
                raise ConnectionResetError
            return result

        with monkeypatch.context() as patch:
            patch.setattr(host.caller.invoke, "side_effect", interrupt)
            if point == "confirmed":
                encode = provider_host.encode

                def disconnected(value: object) -> dict:
                    """本地确认提交后，向上游交付结果前断开。"""
                    if isinstance(value, SendReceipt):
                        raise ConnectionResetError
                    return encode(value)

                patch.setattr(provider_host, "encode", disconnected)
                with pytest.raises(ConnectionResetError):
                    await host.invoke(BROWSER, SEND, body)
            elif point == "cancelled":
                with pytest.raises(asyncio.CancelledError):
                    await host.invoke(BROWSER, SEND, body)
            else:
                with pytest.raises(ProviderFault) as fault:
                    await host.invoke(BROWSER, SEND, body)
                assert (fault.value.code, fault.value.effect) == (
                    ("STORAGE_UNAVAILABLE", "EFFECT_OCCURRED")
                    if point == "saving"
                    else ("CORE_UNAVAILABLE", "UNKNOWN")
                )
        if point != "confirmed":
            assert host.rows(ROWS) == pending
        else:
            assert host.rows(ROWS)[0][1] == stored[0]["message_id"]
    with open_database(sample.path) as db:
        db.execute("DROP TRIGGER IF EXISTS reject")
    async with host.running():
        assert host.calls.count(APPEND[0]) == len(stored)
        response = await host.request(SEND, body, changed=not stored, calls=APPEND)
        assert host.caller.invoke.call_args.args[2]["allow_new"] is (point != "confirmed")
        if stored:
            assert response == {**stored[0], "created": False}
        else:
            assert response["created"] is True
        assert await host.request(SEND, body, calls=APPEND) == {**response, "created": False}
        assert host.caller.invoke.call_args.args[2]["allow_new"] is False
        assert host.rows(ROWS) == [
            (sample.branch, response["message_id"], response["deliveries"][0]["delivery_id"], None)
        ]
        page = await host.request("room_chat_read", sample.scope, calls=["room_transcript_read"])
        assert [item["message_id"] for item in page["turns"]] == [response["message_id"]]


@pytest.mark.parametrize(
    "field",
    [
        "empty",
        "many",
        "client_request_id",
        "message_id",
        "agent_id",
        "branch_id",
        "delivery_id",
        "turn_id",
        "room_id",
        "purpose",
        "target_turn_id",
        "branch_head",
        "sequence",
    ],
)
async def test_invalid_receipt_keeps_original(
    host: SubjectHarness, sample: Sample, field: str
) -> None:
    """Core 已接受，但错址或缺失的回执不构成确认依据。"""
    body = _body(sample)
    async with host.running():
        await host.join()

        def corrupt(result: CallResult) -> CallResult:
            """仅损坏传输中的回包，保留真实 Core 数据。"""
            data = result.value
            (delivery,) = data["deliveries"]
            if field in ("empty", "many"):
                data["deliveries"] = [] if field == "empty" else [delivery, delivery]
            elif field in ("client_request_id", "message_id"):
                data[field] = "wrong"
            elif field == "branch_head":
                data[field]["branch_id"] = "f" * 32
            else:
                delivery[field] = "wrong" if field in ("delivery_id", "turn_id") else "f" * 32
            return result

        host.caller.wait.side_effect = corrupt
        with pytest.raises(ProviderFault) as fault:
            await host.invoke(BROWSER, SEND, body)
        assert (fault.value.code, fault.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        assert host.rows(ROWS) == [(sample.branch, None, None, None)]
        host.caller.wait.side_effect = lambda result: result
        response = await host.request(SEND, body, calls=APPEND)
        assert not response["created"]
        assert host.rows(ROWS)[0][1] == response["message_id"]


@pytest.mark.parametrize("disable", ["exit", "archived", "retiring"])
async def test_pending_after_disablement(
    host: SubjectHarness, sample: Sample, disable: str
) -> None:
    """旧预留遇到明确拒绝仍不得释放，丧失资格后只能查证。"""
    body = _body(sample)
    async with host.running():
        await host.join()
        host.caller.invoke.side_effect = TimeoutError
        with pytest.raises(ProviderFault) as exc:
            await host.invoke(BROWSER, SEND, body)
        assert exc.value.effect == "UNKNOWN"
        host.caller.invoke.side_effect = host._invoke
        if disable == "exit":
            await host.request(
                "room_member_remove",
                {**sample.target, "expected_revision": 1},
                changed=True,
                revision=1,
            )
        elif disable == "archived":
            await host.request(
                "room_archive", {**sample.scope, "expected_revision": 1}, changed=True, revision=1
            )
        else:
            with closing(sqlite3.connect(sample.path, isolation_level=None)) as db:
                db.execute("INSERT INTO agent_deletions(agent_id) VALUES (?)", (sample.agent,))
        await host.request(SEND, body, calls=APPEND, error="ROOM_READ_ONLY")
        assert host.caller.invoke.call_args.args[2]["allow_new"] is False
        await host.request(SEND, {**body, "client_request_id": "new"}, error="ROOM_READ_ONLY")
        assert host.rows(ROWS) == [(sample.branch, None, None, None)]


async def test_no_effect_cleanup_and_conflicting_receipt(
    host: SubjectHarness, sample: Sample
) -> None:
    """新拒绝可释放，迟到的释放与矛盾的确认均不能覆盖已提交记录。"""
    body = _body(sample)
    async with host.running():
        await host.join()
        rejected = {**body, "purpose": "targeted", "target_turn_id": "missing"}
        await host.request(SEND, rejected, calls=APPEND, error="TURN_NOT_FOUND")
        assert not host.rows(ROWS)
        await host.request(SEND, body, calls=APPEND, changed=True)
        rows = host.rows(ROWS)

        def mismatch(result: CallResult) -> CallResult:
            """模拟重放时收到另一份形状合法的投递。"""
            result.value["deliveries"][0]["delivery_id"] = "0" * 32
            return result

        host.caller.wait.side_effect = mismatch
        with pytest.raises(ProviderFault) as fault:
            await host.invoke(BROWSER, SEND, body)
        assert (fault.value.code, fault.value.effect) == ("CORE_UNAVAILABLE", "UNKNOWN")
        assert host.rows(ROWS) == rows
    with open_database(sample.path) as db:
        commands = dispatch_commands(db)
        address = Address(
            **sample.target, client_request_id="original", branch_id=sample.branch, explicit=False
        )
        commands.discard(Reservation(address, True, True))
        assert db.execute(ROWS).fetchone() is not None


async def test_concurrent_handles_share_one_delivery(host: SubjectHarness, sample: Sample) -> None:
    """浏览器与单室句柄并发同号。等待首个回执时，第二个请求不能再次受理。"""
    async with host.running():
        await host.join()
        body = _body(sample)
        accepted, release, entered = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def wait(reply: CallResult) -> CallResult:
            """暂停首次受理的交付，并混入私有字段。"""
            if reply.value["created"]:
                accepted.set()
                await release.wait()
            reply.value["private"] = "hidden"
            reply.value["deliveries"][0]["private"] = "hidden"
            return reply

        host.caller.wait.side_effect = wait
        path = f"/projects/{sample.project}/rooms/{sample.room}"

        async def replay() -> dict:
            """单室路径补充项目和室身份。"""
            entered.set()
            return (
                await host.invoke(
                    replace(BROWSER, provider_object_id=path),
                    SEND,
                    {key: value for key, value in body.items() if key not in sample.scope},
                )
            ).value

        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(host.invoke(BROWSER, SEND, body))
            await accepted.wait()
            retry = tasks.create_task(replay())
            await entered.wait()
            assert host.calls.count(APPEND[0]) == 1
            assert host.rows(ROWS) == [(sample.branch, None, None, None)]
            release.set()
        receipt = first.result().value
        assert "private" not in receipt and "private" not in receipt["deliveries"][0]
        assert retry.result() == {**receipt, "created": False}
        assert [call.args[2]["allow_new"] for call in host.caller.invoke.call_args_list] == [
            True,
            False,
        ]
        assert host.rows(ROWS)[0][1] == receipt["message_id"]


def test_transaction_trace_and_explicit_branch(sample: Sample) -> None:
    """跟踪事务边界和写入列，显式标志不符时确认与释放均无效。"""
    with open_database(sample.path) as db:
        db.execute(
            "INSERT INTO room_members VALUES (?,?,?,1)", (sample.room, sample.agent, sample.branch)
        )
        commands = dispatch_commands(db)
        trace = []
        db.set_trace_callback(trace.append)
        reservation = commands.prepare(
            RoomChatSendInputDTO(**_body(sample), branch_id=sample.branch)
        )
        address = reservation.address
        assert trace[0] == "BEGIN IMMEDIATE" and trace[-1] == "COMMIT"
        assert sum("INSERT INTO room_turns" in sql for sql in trace) == 1
        trace.clear()
        wrong = replace(address, explicit=False)
        commands.discard(Reservation(wrong, True, True))
        with pytest.raises(SubjectError) as error:
            commands.record(wrong, "a" * 32, "b" * 32, None)
        assert error.value.code == "IDEMPOTENCY_CONFLICT" and trace[-1] == "ROLLBACK"
        trace.clear()
        commands.record(address, "a" * 32, "b" * 32, "c" * 32)
        assert trace[0] == "BEGIN IMMEDIATE" and trace[-1] == "COMMIT"
        writes = [
            sql.split(" SET ")[1].split(" WHERE ")[0] for sql in trace if sql.startswith("UPDATE ")
        ]
        assert writes == [
            f"message_id='{'a' * 32}',delivery_id='{'b' * 32}'",
            f"turn_id='{'c' * 32}'",
        ]
        before = db.total_changes
        commands.record(address, "a" * 32, "b" * 32, "c" * 32)
        assert db.total_changes == before and not db.in_transaction
