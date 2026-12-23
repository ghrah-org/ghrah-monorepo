"""在真实主库验证项目投影、并发提交与恢复。"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.bootstrap.rooms import room_commands
from ghrah_subject.entity.room_directory import (
    RoomCreateInputDTO,
    RoomCreateOutputDTO,
    RoomListInputDTO,
)
from ghrah_subject.projects import Projects, project_queries, require_project
from ghrah_subject.results import StorageError, SubjectError, Write
from ghrah_subject.serialization import encode
from ghrah_subject.storage import open_database, transaction
from ghrah_subject.workspaces import Workspaces


def test_columns_stay_private_and_queries_are_read_only(tmp_path: Path) -> None:
    """内部列不能通过详情、列表、状态或回执流出，查询可在只读连接工作。"""
    with open_database(tmp_path / "main.db") as db:
        db.execute("ALTER TABLE projects ADD COLUMN storage_note TEXT DEFAULT 'internal'")
        projects = Projects(db)
        created = projects.create("user", request_id="r", name="甲")
        pid = created.value["project_id"]
        expected = {
            "project_id": pid,
            "name": "甲",
            "description": "",
            "archived": False,
            "revision": 0,
            "on_restart": "resume",
        }
        assert created == Write(expected, True)
        assert json.loads(db.execute("SELECT result FROM requests").fetchone()[0]) == expected
        current = {**expected, "revision": 1, "name": "乙", "on_restart": "drop"}
        assert projects.update(
            project_id=pid, name="乙", description="", expected_revision=0, on_restart="drop"
        ) == Write(current, True)
        db.execute("PRAGMA query_only = ON")
        writes = db.total_changes
        reads = project_queries(db)
        for _ in range(2):
            assert reads.get(project_id=pid) == current
            assert reads.list() == {"items": [current], "next_cursor": None}
            assert require_project(db, pid) == {"archived": False, "on_restart": "drop"}
            assert reads.other_ids(pid) == ()
        assert db.total_changes == writes and not db.in_transaction


def test_creation_failure_rolls_back_and_restart_replays(tmp_path: Path) -> None:
    """回执落库失败时项目也回滚，重开后兼容旧回执且不暴露历史附加列。"""
    path = tmp_path / "main.db"
    with open_database(path) as db:
        projects = Projects(db)
        db.execute(
            """CREATE TEMP TRIGGER reject_receipt BEFORE INSERT ON requests
               WHEN EXISTS (SELECT 1 FROM projects)
               BEGIN SELECT RAISE(ABORT, 'receipt failed'); END"""
        )
        with pytest.raises(StorageError) as failure:
            projects.create("user", request_id="r", name="甲")
        assert isinstance(failure.value.__cause__, sqlite3.IntegrityError)
        assert not db.in_transaction
        assert projects.list()["items"] == []
        assert db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
        db.execute("DROP TRIGGER reject_receipt")
        first = projects.create("user", request_id="r", name="甲")
        projects.archive(project_id=first.value["project_id"], expected_revision=0)
    with open_database(path) as db:
        projects = Projects(db)
        assert projects.create("user", request_id="r", name="甲") == Write(first.value, False)
        legacy = {**first.value, "storage_note": "internal"}
        del legacy["on_restart"]
        db.execute("UPDATE requests SET result = ?", (json.dumps(legacy),))
        assert projects.create("user", request_id="r", name="甲") == Write(first.value, False)
        assert projects.list()["items"] == []


def test_competing_updates_commit_once(tmp_path: Path) -> None:
    """两条独立连接同时以修订 0 写入，只有一项修改生效。"""
    path = tmp_path / "main.db"
    with open_database(path) as db:
        projects = Projects(db)
        pid = projects.create("user", request_id="r", name="甲").value["project_id"]
        ready = Barrier(2, timeout=5)

        def update(name: str) -> Write | str:
            with closing(sqlite3.connect(path, isolation_level=None)) as conn:
                conn.row_factory = sqlite3.Row
                ready.wait()
                try:
                    return Projects(conn).update(
                        project_id=pid, name=name, description="", expected_revision=0
                    )
                except SubjectError as exc:
                    return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(update, ["乙", "丙"]))
        current = projects.get(project_id=pid)
        assert current["revision"] == 1 and current["name"] in {"乙", "丙"}
        assert results.count("REVISION_CONFLICT") == 1
        assert results.count(Write(current, True)) == 1


def test_child_checks_see_current_transaction_and_preserve_replay(tmp_path: Path) -> None:
    """子资源状态读取复用事务，归档后仅允许重放已提交的创建。"""
    with open_database(tmp_path / "main.db") as db:
        projects, rooms = Projects(db), room_queries(db).directory
        pid = projects.create("user", request_id="p", name="甲").value["project_id"]
        with pytest.raises(SubjectError) as blocked, transaction(db):
            db.execute("UPDATE projects SET archived=1 WHERE project_id=?", (pid,))
            require_project(db, pid, writable=True)
        assert blocked.value.code == "PROJECT_ARCHIVED"
        assert not projects.get(project_id=pid)["archived"]
        first = room_commands(db).create("user", RoomCreateInputDTO(pid, "r", "会话"))
        projects.archive(project_id=pid, expected_revision=0)
        replay = room_commands(db).create("user", RoomCreateInputDTO(pid, "r", "会话"))
        assert replay == RoomCreateOutputDTO(first.value, False)
        with pytest.raises(SubjectError) as denied:
            room_commands(db).create("user", RoomCreateInputDTO(pid, "new", "会话"))
        assert denied.value.code == "PROJECT_ARCHIVED"
        assert encode(rooms.list(RoomListInputDTO(pid)))["items"] == [encode(first.value)]


def test_archived_project_keeps_its_own_mounts(tmp_path: Path) -> None:
    """归档不删除挂载，其他项目也不能通过挂载标识读取其目录。"""
    directory = tmp_path / "private"
    directory.mkdir()
    with open_database(tmp_path / "main.db") as db:
        projects, workspaces = Projects(db), Workspaces(db)
        pid = projects.create("user", request_id="p", name="甲").value["project_id"]
        other = projects.create("user", request_id="q", name="乙").value["project_id"]
        attached = workspaces.attach(
            "user",
            project_id=other,
            request_id="w",
            expected_revision=0,
            name="专用",
            path=str(directory),
        )
        projects.archive(project_id=other, expected_revision=0)
        assert other in project_queries(db).other_ids(pid)
        mount = attached.value["workspace_id"]
        assert workspaces.get(project_id=other, workspace_id=mount)["path"] == str(directory)
        assert workspaces.list(project_id=pid)["items"] == []
        with pytest.raises(SubjectError) as missing:
            workspaces.get(project_id=pid, workspace_id=mount)
        assert missing.value.code == "NOT_FOUND"
