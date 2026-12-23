"""目录的只读性、快照一致性、分页边界与公开契约。"""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from pathlib import Path

import pytest
import yaml
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.entity.common import StorageError, SubjectError
from ghrah_subject.entity.room_directory import (
    MemberSummary,
    RoomGetInputDTO,
    RoomGetOutputDTO,
    RoomItem,
    RoomListInputDTO,
)
from ghrah_subject.serialization import encode
from ghrah_subject.service.room_directory.queries import RoomDirectoryQueries
from ghrah_subject.storage import open_database
from jsonschema import Draft202012Validator

from . import host as harness

SCHEMAS = Path(__file__).resolve().parents[2] / "protocol/subject/project"


class DirectoryMemory:
    def __init__(self, items):
        self.items = items

    def scan(self, project_id, after, count, include_archived, summary):
        if project_id != self.items[0].project_id:
            return None
        return tuple(
            replace(item, member_summary=MemberSummary(0, ()) if summary else None)
            for item in self.items
            if item.room_id > after and (include_archived or not item.archived)
        )[:count]

    def room(self, project_id, room_id, summary):
        for item in self.items:
            if (project_id, room_id) == (item.project_id, item.room_id):
                values = asdict(item)
                if summary:
                    values["member_summary"] = MemberSummary(0, ())
                return RoomGetOutputDTO(**values)
        return None


@pytest.fixture(params=["memory", "sqlite"])
def directory(request, sample):
    items = tuple(
        RoomItem(f"{n:032x}", sample.foreign, "中文室" + str(n), n == 2, n) for n in range(1, 23)
    )
    if request.param == "memory":
        yield RoomDirectoryQueries(DirectoryMemory(items)), items
        return
    with open_database(sample.path) as db:
        db.executemany(
            "INSERT INTO rooms(room_id,project_id,name,archived,revision) VALUES(?,?,?,?,?)",
            [(r.room_id, r.project_id, r.name, r.archived, r.revision) for r in reversed(items)],
        )
        db.execute("PRAGMA query_only=ON")
        before = db.total_changes
        yield room_queries(db).directory, items
        assert db.total_changes == before and not db.in_transaction


def test_directory_page_and_detail_share_the_public_shape(directory):
    directory, items = directory
    project = items[0].project_id
    query = RoomListInputDTO(project)
    first = directory.list(query)
    assert first.items == (items[0], *items[2:21])
    assert first.next_cursor == items[20].room_id
    last = directory.list(replace(query, cursor=first.next_cursor))
    assert last.items == (items[-1],) and last.next_cursor is None
    assert "member_summary" not in encode(first)["items"][0]
    page = directory.list(
        replace(query, include_archived=True, limit=2, include_member_summary=True)
    )
    assert page.next_cursor == items[1].room_id
    assert page.items[1].archived is True
    ref = RoomGetInputDTO(project, items[1].room_id, True)
    assert encode(directory.get(ref)) == encode(page.items[1])
    assert page.items[1].member_summary == MemberSummary(0, ())
    assert "member_summary" not in encode(directory.get(replace(ref, include_member_summary=False)))
    with pytest.raises(SubjectError) as missing:
        directory.get(replace(ref, project_id="f" * 32))
    assert missing.value.code == "NOT_FOUND"


@pytest.mark.parametrize("summary", [False, True])
def test_room_budget_counts_utf8_and_omits_unrequested_summary(sample, summary):
    with open_database(sample.path) as db:
        service = room_queries(db).directory
        query = RoomListInputDTO(sample.project, include_member_summary=summary)
        keys = sorted((sample.room, sample.other))

        def rename(key, name):
            db.execute("UPDATE rooms SET name=? WHERE room_id=?", (name, key))

        rename(keys[0], "中" * 6200)
        rename(keys[1], "乙")
        rows = encode(service.list(query))["items"]
        remaining = 38000 - sum(len(json.dumps(row, ensure_ascii=False).encode()) for row in rows)
        rename(keys[1], "乙" + "x" * remaining)
        assert service.list(query).next_cursor is None
        rename(keys[1], "乙" + "x" * (remaining + 1))
        first = service.list(query)
        assert first.next_cursor == keys[0] and len(first.items) == 1
        assert service.list(replace(query, cursor=first.next_cursor)).items[0].room_id == keys[1]
        rename(keys[0], "中" * 13000)
        with pytest.raises(SubjectError) as exc:
            service.list(query)
        assert exc.value.code == "RECORD_TOO_LARGE"


def _state(db, path):
    files = {
        p.relative_to(path.parent): p.read_bytes()
        for p in path.parent.rglob("*")
        if p.is_file() and not p.name.endswith((".lock", "-wal", "-shm"))
    }
    return db.total_changes, tuple(db.iterdump()), files


async def test_all_queries_run_on_read_only_database_and_match_contract(host, sample, monkeypatch):
    async with host.running():
        await host.join()
    with open_database(sample.path) as db:
        for table in ("rooms", "room_members", "project_agents"):
            db.execute(f"ALTER TABLE {table} ADD COLUMN private_probe TEXT DEFAULT 'hidden'")
    with closing(
        sqlite3.connect(f"{sample.path.as_uri()}?mode=ro", uri=True, isolation_level=None)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")

        @contextmanager
        def read_only(path):
            assert path == sample.path
            yield db

        monkeypatch.setattr(harness.entry, "open_database", read_only)
        before = _state(db, sample.path)
        async with host.running():
            path = f"/projects/{sample.project}/rooms"
            for action, args in (
                ("room_list", {"project_id": sample.project, "include_member_summary": True}),
                ("room_get", {**sample.scope, "include_member_summary": True}),
                ("room_member_list", sample.scope),
            ):
                sql = []
                db.set_trace_callback(sql.append)
                value = await host.request(action, args)
                scope = path if action == "room_list" else path + "/" + sample.room
                params = {k: v for k, v in args.items() if k not in sample.scope}
                assert await host.request(action, params, path=scope) == value
                db.set_trace_callback(None)
                assert not db.in_transaction
                assert all(
                    statement.strip().upper().startswith(("SELECT", "WITH", "BEGIN", "ROLLBACK"))
                    for statement in sql
                )
                assert "SELECT *" not in " ".join(sql).upper()
                assert "hidden" not in json.dumps(value)
                spec = yaml.safe_load((SCHEMAS / f"{action}.yaml").read_text())
                for key, record in (("input", args), ("input", spec["example"]), ("output", value)):
                    Draft202012Validator.check_schema(spec[key])
                    Draft202012Validator(spec[key]).validate(record)
                assert _state(db, sample.path) == before
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_queries_do_not_initialize_a_data_root(tmp_path):
    missing = tmp_path / "absent" / "project.sqlite3"
    with closing(sqlite3.connect(":memory:")) as db:
        services = room_queries(db)
        with pytest.raises(StorageError):
            services.directory.list(RoomListInputDTO("a" * 32))
        assert not db.execute("SELECT name FROM sqlite_schema").fetchall()
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(missing.as_uri() + "?mode=ro", uri=True)
    assert not missing.parent.exists()


@pytest.mark.parametrize("action", ["room_list", "room_get", "room_member_list"])
async def test_strict_resource_inputs(host, sample, action):
    scope = {"project_id": sample.project} if action == "room_list" else sample.scope
    invalid = [{"member_summary": {}}, {"principal": "other"}, {"project_id": "x"}]
    if action != "room_get":
        invalid += [{"limit": value} for value in (0, 21, True, 1.0)]
        invalid += [{"cursor": ""}, {"cursor": "A" * 32}, {"cursor": False}]
    if action != "room_member_list":
        invalid += [{"include_member_summary": 1}, {"include_member_summary": None}]
    invalid += [{"include_removed": 0}, {"include_archived": 1}]
    async with host.running():
        for extra in invalid:
            await host.request(action, {**scope, **extra}, error="INVALID_ARGUMENT")
        await host.request(action, {**scope, "project_id": "f" * 32}, error="NOT_FOUND")
        if action != "room_list":
            await host.request(action, {**scope, "project_id": sample.foreign}, error="NOT_FOUND")


@pytest.mark.parametrize("action", ["room_list", "room_get"])
def test_summary_and_directory_share_snapshot_across_concurrent_deletion(sample, action):
    with (
        open_database(sample.path) as db,
        closing(sqlite3.connect(sample.path, isolation_level=None)) as other,
    ):
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.execute(
            "INSERT INTO room_members(room_id,agent_id,default_branch_id,active) VALUES (?,?,?,1)",
            (sample.room, sample.agent, sample.branch),
        )

        def read():
            rooms = room_queries(db).directory
            if action == "room_get":
                return encode(
                    rooms.get(RoomGetInputDTO(**sample.scope, include_member_summary=True))
                )
            page = encode(rooms.list(RoomListInputDTO(sample.project, include_member_summary=True)))
            return next(r for r in page["items"] if r["room_id"] == sample.room)

        writes = []

        def after_directory(sql):
            if sql.lstrip().startswith("WITH ranked") and not writes:
                other.execute("BEGIN IMMEDIATE")
                other.execute("UPDATE rooms SET revision=1 WHERE room_id=?", (sample.room,))
                other.execute("INSERT INTO agent_deletions(agent_id) VALUES (?)", (sample.agent,))
                other.commit()
                writes.append(sql)

        db.set_trace_callback(after_directory)
        first = read()
        db.set_trace_callback(None)
        assert len(writes) == 1
        assert first["revision"] == 0 and first["member_summary"]["count"] == 1
        second = read()
        assert second["revision"] == 1
        assert second["member_summary"] == {"count": 0, "preview": []}
