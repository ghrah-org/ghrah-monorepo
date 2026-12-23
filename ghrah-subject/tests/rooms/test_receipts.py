"""Room 创建首次回执与跨连接写入边界。"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier, Event

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.bootstrap import provider_host
from ghrah_subject.bootstrap.rooms import room_commands
from ghrah_subject.entity.common import StorageError, SubjectError
from ghrah_subject.entity.room_directory import (
    RoomArchiveInputDTO,
    RoomCreateInputDTO,
    RoomRestoreInputDTO,
    RoomUpdateInputDTO,
)
from ghrah_subject.serialization import encode
from ghrah_subject.storage import once, open_database

from .conftest import Sample
from .host import BROWSER, SubjectHarness


def _verify(db: sqlite3.Connection) -> None:
    assert db.execute("PRAGMA user_version").fetchone()[0] == 15
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("failure", ["after_room", "before_receipt", "ignored_receipt", "commit"])
def test_create_is_atomic_across_reopen(sample: Sample, failure: str) -> None:
    """插室、保存回执和最终提交任一环节失败都不能留下部分结果。"""
    req = RoomCreateInputDTO(sample.project, "receipt", "新室")
    with open_database(sample.path) as db:
        before = tuple(db.iterdump())
        if failure == "commit":

            def authorize(op, arg, *_):
                if op == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(authorize)
        else:
            step = (
                "AFTER INSERT ON rooms" if failure == "after_room" else "BEFORE INSERT ON requests"
            )
            abort = "IGNORE" if failure == "ignored_receipt" else "ABORT, 'injected'"
            db.execute(f"""CREATE TEMP TRIGGER interrupt {step}
                           WHEN EXISTS(SELECT 1 FROM rooms WHERE name='新室')
                           BEGIN SELECT RAISE({abort}); END""")
        trace = []
        db.set_trace_callback(trace.append)
        with pytest.raises(StorageError):
            room_commands(db).create("owner", req)
        db.set_trace_callback(None)
        db.set_authorizer(None)
        assert trace[0] == "BEGIN IMMEDIATE" and trace[-1] == "ROLLBACK"
        assert not db.in_transaction
        assert tuple(db.iterdump()) == before

    with open_database(sample.path) as db:
        _verify(db)
        assert tuple(db.iterdump()) == before
        result = room_commands(db).create("owner", req)
        assert result.changed and result.value.revision == 0
    with open_database(sample.path) as db:
        _verify(db)
        for _ in range(2):
            assert room_commands(db).create("owner", req) == replace(result, changed=False)
        assert db.execute("SELECT COUNT(*) FROM rooms WHERE name='新室'").fetchone()[0] == 1
        assert (
            db.execute("SELECT COUNT(*) FROM requests WHERE request_id='receipt'").fetchone()[0]
            == 1
        )


async def test_committed_response_lost_and_reauthorized(
    host: SubjectHarness, sample: Sample, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在提交后中断响应编码。重开宿主核对资源、授权和两次重放。"""
    body = {"request_id": "lost", "name": " 第三室 ", "project_id": sample.project}
    async with host.running():
        with monkeypatch.context() as patch:

            def disconnect(_):
                raise ConnectionResetError

            patch.setattr(provider_host, "encode", disconnect)
            with pytest.raises(ConnectionResetError):
                await host.invoke(BROWSER, "room_create", body)
        [(room_id,)] = host.rows("SELECT room_id FROM rooms WHERE name='第三室'")
        await host.request(
            "room_archive",
            {"room_id": room_id, "project_id": sample.project, "expected_revision": 0},
            changed=True,
            revision=1,
        )
    async with host.running():
        path = f"/projects/{sample.project}/rooms"
        first = await host.request("room_create", body, room_id=room_id)
        assert first == {
            "room_id": room_id,
            "project_id": sample.project,
            "name": "第三室",
            "archived": False,
            "revision": 0,
        }
        assert (
            await host.request(
                "room_create", {"request_id": "lost", "name": "第三室"}, path=path, room_id=room_id
            )
            == first
        )
        await host.request(
            "room_create",
            {**body, "project_id": sample.foreign},
            path=path,
            error="INVALID_ARGUMENT",
        )
        with pytest.raises(ProviderFault) as exc:
            await host.invoke(replace(BROWSER, principal="outsider"), "room_create", body)
        assert (exc.value.code, exc.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
    async with host.running(revoke=("room_create",)):
        with pytest.raises(ProviderFault) as exc:
            await host.invoke(BROWSER, "room_create", body)
        assert (exc.value.code, exc.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
    assert host.rows("SELECT room_id,archived,revision FROM rooms WHERE name='第三室'") == [
        (room_id, 1, 1)
    ]
    assert len(host.rows("SELECT result FROM requests WHERE request_id='lost'")) == 1
    assert host.calls == []


def test_legacy_receipt_projection_and_encoding(sample: Sample) -> None:
    """以原 once 写入旧回执，再用同一函数核对新回执可回退。"""
    with open_database(sample.path) as db:
        rooms = room_commands(db)
        args = {"project_id": sample.project, "name": "旧室"}
        snapshot = {**args, "room_id": "a" * 32, "revision": 0, "archived": False}
        once(
            db,
            "owner",
            "room_create",
            "old",
            args,
            lambda: {**snapshot, "private": "secret", "member_summary": {"private": True}},
        )
        trace = []
        db.set_trace_callback(trace.append)
        result = rooms.create("owner", RoomCreateInputDTO(request_id="old", **args))
        db.set_trace_callback(None)
        assert not result.changed and encode(result.value) == snapshot
        assert trace[0] == "BEGIN IMMEDIATE" and trace[-1] == "COMMIT"
        assert len(trace) == 3 and "FROM requests" in trace[1]
        req = RoomCreateInputDTO(sample.project, "new", "  新室 ")
        created = rooms.create("owner", req)
        replay = once(
            db,
            "owner",
            "room_create",
            "new",
            {**args, "name": "新室"},
            lambda: pytest.fail("重复创建"),
        )
        assert not replay.changed and replay.value == encode(created.value)
        db.execute(
            "UPDATE requests SET result=? WHERE request_id='new'", (json.dumps({"name": "损坏"}),)
        )
        before = db.total_changes
        with pytest.raises(StorageError):
            rooms.create("owner", req)
        assert db.total_changes == before and not db.in_transaction


def _connect(sample: Sample) -> sqlite3.Connection:
    db = sqlite3.connect(sample.path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@pytest.mark.parametrize("case", ["same", "different", "revision"])
def test_contending_writers(sample: Sample, case: str) -> None:
    """两个独立连接争抢同一请求号或同一修订，只允许一次生效。"""
    ready = Barrier(2, timeout=5)

    def write(name: str):
        with closing(_connect(sample)) as db:
            commands = room_commands(db)
            ready.wait()
            try:
                if case == "revision":
                    return commands.update(RoomUpdateInputDTO(sample.project, sample.room, 0, name))
                return commands.create("owner", RoomCreateInputDTO(sample.project, "race", name))
            except SubjectError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ("新名称", " 新名称 " if case == "same" else "另一个名称")))
    [winner] = [r for r in results if not isinstance(r, str) and r.changed]
    with open_database(sample.path) as db:
        _verify(db)
        saved = db.execute("SELECT result FROM requests WHERE request_id='race'").fetchall()
        if case == "revision":
            assert "REVISION_CONFLICT" in results and not saved
            current = db.execute(
                "SELECT name,revision FROM rooms WHERE room_id=?", (sample.room,)
            ).fetchone()
            assert tuple(current) == (winner.value.name, 1)
        else:
            assert [json.loads(row[0]) for row in saved] == [encode(winner.value)]
            assert db.execute("SELECT COUNT(*) FROM rooms").fetchone()[0] == 3
            if case == "same":
                assert replace(winner, changed=False) in results
            else:
                assert "IDEMPOTENCY_CONFLICT" in results


@pytest.mark.parametrize("action", ["create", "restore"])
def test_archive_project_before_room_lock(sample: Sample, action: str) -> None:
    """以事务开始信号协调先后，等待项目归档提交的写者必须按锁内状态判定。"""
    started = Event()

    def waiting_writer():
        with closing(_connect(sample)) as db:

            def trace(sql: str):
                if sql == "BEGIN IMMEDIATE":
                    started.set()

            db.set_trace_callback(trace)
            commands = room_commands(db)
            if action == "create":
                return commands.create("owner", RoomCreateInputDTO(sample.project, "late", "新室"))
            return commands.restore(RoomRestoreInputDTO(sample.project, sample.room, 1))

    with open_database(sample.path) as db, ThreadPoolExecutor(max_workers=1) as pool:
        commands = room_commands(db)
        commands.archive(RoomArchiveInputDTO(sample.project, sample.room, 0))
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE projects SET archived=1, revision=revision+1 WHERE project_id=?",
            (sample.project,),
        )
        before = tuple(db.iterdump())
        future = pool.submit(waiting_writer)
        try:
            assert started.wait(timeout=5)
        finally:
            db.commit()
        with pytest.raises(SubjectError) as exc:
            future.result(timeout=5)
        assert exc.value.code == "PROJECT_ARCHIVED"
        original = commands.create("owner", RoomCreateInputDTO(sample.project, "first", "甲室"))
        assert not original.changed and original.value.room_id == sample.room
        assert tuple(db.iterdump()) == before
        _verify(db)
