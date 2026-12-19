"""固定旧主库样本、目录回归与首次轮次定位的现状。"""

import sqlite3

import pytest
from ghrah_subject.bootstrap.rooms import room_commands
from ghrah_subject.entity.room_directory import RoomCreateInputDTO
from ghrah_subject.rooms import Rooms
from ghrah_subject.serialization import encode
from ghrah_subject.storage import open_database


def test_empty_database_is_version_15(tmp_path):
    with open_database(tmp_path / "empty.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 15
        for table in ("rooms", "room_members", "room_turns", "room_attachments", "requests"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


async def test_only_registered_local_identity_can_enter(sample, host):
    async with host.running():
        ((pending, registered),) = host.rows(
            "SELECT core_request_id,agent_id FROM agent_creations WHERE request_id='pending'"
        )
        assert registered is None
        assert not host.rows("SELECT 1 FROM room_members")
        assert not host.rows("SELECT 1 FROM project_workspaces")
        for agent, error in (
            (pending, "NOT_FOUND"),
            (sample.archived, "AGENT_ARCHIVED"),
            (sample.deleting, "AGENT_RETIRED"),
            (sample.outsider, "NOT_FOUND"),
        ):
            await host.request(
                "room_member_add",
                {**sample.scope, "agent_id": agent, "expected_revision": 0},
                error=error,
            )
        assert (await host.join())["default_branch_id"] == sample.branch
        assert host.rows("SELECT room_id,agent_id FROM room_members") == [
            (sample.room, sample.agent)
        ]


async def test_shared_branch_exit_reentry_and_first_receipt_survive_restart(host, sample):
    async with host.running():
        for room in (sample.room, sample.other):
            target = {**sample.target, "room_id": room}
            await host.join(scope=target)
            await host.request(
                "room_member_remove", {**target, "expected_revision": 1}, changed=True, revision=1
            )
        await host.join(revision=2)
        await host.request(
            "room_archive", {**sample.scope, "expected_revision": 3}, changed=True, revision=1
        )
    with open_database(sample.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 15
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        rooms = Rooms(db)
        replay = room_commands(db).create(
            "owner", RoomCreateInputDTO(sample.project, "first", "甲室")
        )
        assert not replay.changed and encode(replay.value) == {
            **sample.scope,
            "name": "甲室",
            "archived": False,
            "revision": 0,
        }
        assert rooms.get(**sample.scope)["archived"]
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT room_id,default_branch_id,active,revision "
                "FROM room_members JOIN rooms USING(room_id) ORDER BY active"
            )
        ] == [(sample.other, sample.branch, 0, 2), (sample.room, sample.branch, 1, 4)]


async def test_directory_excludes_private_columns(sample, host):
    with open_database(sample.path) as db:
        db.execute("ALTER TABLE rooms ADD COLUMN private_probe TEXT DEFAULT 'hidden'")
    async with host.running():
        detail = await host.request("room_get", sample.scope)
        page = await host.request("room_list", {"project_id": sample.project})
        assert detail == {**sample.scope, "name": "甲室", "archived": False, "revision": 0}
        assert len(page["items"]) == 2
        assert all(item.keys() == detail.keys() for item in page["items"])


async def test_deleting_member_excluded_from_both_summary_and_list(host, sample):
    async with host.running():
        await host.join()
    with open_database(sample.path) as db:
        db.execute("INSERT INTO agent_deletions(agent_id) VALUES (?)", (sample.agent,))
    async with host.running():
        item = await host.request("room_get", {**sample.scope, "include_member_summary": True})
        page = await host.request(
            "room_list", {"project_id": sample.project, "include_member_summary": True}
        )
        assert item in page["items"]
        assert item["member_summary"] == {"count": 0, "preview": []}
        assert await host.request("room_member_list", sample.scope) == {
            "items": [],
            "next_cursor": None,
        }


def test_known_first_turn_lookup_writes_on_a_read(sample):
    with open_database(sample.path) as db:
        rooms = Rooms(db)
        for key in ("reserved", "confirmed"):
            rooms.prepare_turn(
                key, sample.room, sample.agent, sample.branch, explicit=False, allow_new=True
            )
        turn = dict(agent_id=sample.agent, branch_id=sample.branch, delivery_id="d" * 32)
        rooms.record_turn("confirmed", "c" * 32, turn)
    with open_database(sample.path) as db:
        rooms = Rooms(db)
        turn["turn_id"] = "e" * 32
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT client_request_id,message_id,delivery_id,turn_id "
                "FROM room_turns ORDER BY client_request_id"
            )
        ] == [("confirmed", "c" * 32, "d" * 32, None), ("reserved", None, None, None)]
        db.execute("PRAGMA query_only=ON")
        before = db.total_changes
        with pytest.raises(
            sqlite3.OperationalError, match="attempt to write a readonly database"
        ) as exc:
            rooms.turn_room(sample.agent, turn, room_id=sample.room)
        assert exc.value.sqlite_errorcode == sqlite3.SQLITE_READONLY
        assert db.total_changes == before
        db.execute("PRAGMA query_only=OFF")
        assert rooms.turn_room(sample.agent, turn, room_id=sample.room) == sample.room
        assert db.total_changes - before == 1
        db.execute("PRAGMA query_only=ON")
        assert rooms.turn_room(sample.agent, turn, room_id=sample.room) == sample.room
        assert rooms.turn_room(sample.agent, turn, room_id=sample.other) is None
        assert db.total_changes - before == 1
        assert (
            db.execute(
                "SELECT turn_id FROM room_turns WHERE client_request_id='confirmed'"
            ).fetchone()[0]
            == turn["turn_id"]
        )
