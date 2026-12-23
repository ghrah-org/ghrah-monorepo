import sqlite3
from contextlib import closing

import pytest
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.bootstrap.rooms import room_commands
from ghrah_subject.entity.room_directory import (
    RoomArchiveInputDTO,
    RoomCreateInputDTO,
    RoomGetInputDTO,
    RoomListInputDTO,
    RoomRestoreInputDTO,
    RoomUpdateInputDTO,
)
from ghrah_subject.projects import Projects
from ghrah_subject.serialization import encode
from ghrah_subject.storage import SubjectError, once, open_database
from ghrah_subject.workspace_runs import WorkspaceRuns
from ghrah_subject.workspace_store import FILE
from ghrah_subject.workspaces import Workspaces


def test_project_room_archive_scope_revision_and_reopen(tmp_path):
    path = tmp_path / "project.sqlite3"
    with open_database(path) as db:
        projects, rooms, commands = Projects(db), room_queries(db).directory, room_commands(db)
        args = {"request_id": "one", "name": "甲", "description": "项目"}
        created = projects.create("caller", **args)
        first = created.value["project_id"]
        replay = projects.create("caller", **args)
        assert replay.value == created.value and not replay.changed
        with pytest.raises(SubjectError) as conflict:
            projects.create("caller", **(args | {"name": "另一个"}))
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        second = projects.create("caller", request_id="two", name="乙").value["project_id"]
        page = projects.list(limit=1)
        remaining = projects.list(cursor=page["next_cursor"])
        assert {item["project_id"] for item in page["items"] + remaining["items"]} == {
            first,
            second,
        }
        room = commands.create("caller", RoomCreateInputDTO(first, "room", "Room")).value
        room_id = room.room_id
        with pytest.raises(SubjectError) as missing:
            rooms.get(RoomGetInputDTO(second, room_id))
        assert missing.value.code == "NOT_FOUND"
        assert rooms.list(RoomListInputDTO(second)).items == ()
        archived = commands.archive(RoomArchiveInputDTO(first, room_id, 0)).value
        assert rooms.list(RoomListInputDTO(first)).items == ()
        assert encode(rooms.list(RoomListInputDTO(first, include_archived=True)))["items"] == [
            encode(archived)
        ]
        projects.archive(project_id=first, expected_revision=0)
        with pytest.raises(SubjectError) as blocked:
            commands.restore(RoomRestoreInputDTO(first, room_id, 1))
        assert blocked.value.code == "PROJECT_ARCHIVED"
    with open_database(path) as db:
        projects, rooms, commands = Projects(db), room_queries(db).directory, room_commands(db)
        assert projects.get(project_id=first)["archived"]
        projects.restore(project_id=first, expected_revision=1)
        assert rooms.get(RoomGetInputDTO(first, room_id)).archived
        with pytest.raises(SubjectError) as stale:
            commands.restore(RoomRestoreInputDTO(first, room_id, 0))
        assert stale.value.code == "REVISION_CONFLICT"
        restored = commands.restore(RoomRestoreInputDTO(first, room_id, 1)).value
        updated = commands.update(
            RoomUpdateInputDTO(first, room_id, restored.revision, "会议")
        ).value
        assert updated.room_id == room_id and updated.name == "会议"


def test_workspace_normalizes_all_roots_and_rejects_invalid_tail_atomically(tmp_path):
    workspace = tmp_path / "workspace"
    roots = [workspace / str(i) for i in range(9)]
    for path in roots:
        path.mkdir(parents=True)
    with open_database(tmp_path / "project.sqlite3") as db:
        workspaces = Workspaces(db)
        runs = WorkspaceRuns(workspaces)
        project_id = Projects(db).create("admin", request_id="p", name="项目").value["project_id"]
        mount = workspaces.attach(
            "admin",
            request_id="ws",
            project_id=project_id,
            expected_revision=0,
            name="工作区",
            path=str(workspace),
        ).value
        scope = {"project_id": project_id, "agent_id": "agent"}
        override = {"workspace_id": mount["workspace_id"], "subpath": "8"}
        paths = list(map(str, roots))

        def configure(revision, read, write):
            return runs.configure(
                **scope,
                expected_revision=revision,
                override=override,
                read_roots=read,
                write_roots=write,
            )

        saved = configure(mount["revision"], paths, paths).value
        revision = saved["revision"]
        repeated = configure(revision, [*paths, paths[0]], [*paths, paths[8] + "/."])
        assert not repeated.changed and repeated.value == saved
        runs.prepare("owner", **scope, instance_id="run")
        effective = runs.scope("owner", **scope, instance_id="run")
        assert effective.read == effective.write == tuple(roots)
        assert effective.cwd == roots[-1]
        running = runs.get(**scope)
        outside = tmp_path / "outside"
        outside.mkdir()
        for read, write in (([*paths, str(outside)], paths), (paths[:-1], paths)):
            with pytest.raises(SubjectError) as denied:
                configure(revision, read, write)
            assert denied.value.code == "ACCESS_DENIED"
            assert runs.get(**scope) == running


def test_workspace_grant_removal_survives_an_unavailable_saved_directory(tmp_path):
    workspace = tmp_path / "workspace"
    missing, output = workspace / "missing", workspace / "out"
    missing.mkdir(parents=True)
    output.mkdir()
    with open_database(tmp_path / "project.sqlite3") as db:
        workspaces = Workspaces(db)
        runs = WorkspaceRuns(workspaces)
        project_id = (
            Projects(db).create("admin", request_id="project", name="项目").value["project_id"]
        )
        mount = workspaces.attach(
            "admin",
            request_id="workspace",
            project_id=project_id,
            expected_revision=0,
            name="工作区",
            path=str(workspace),
        ).value
        scope = {"project_id": project_id, "agent_id": "agent"}
        override = {"workspace_id": mount["workspace_id"], "subpath": missing.name}
        initial = runs.configure(
            **scope,
            expected_revision=mount["revision"],
            override=override,
            read_roots=[str(missing), str(output)],
            write_roots=[str(output)],
        ).value

        missing.rmdir()
        revoked = runs.configure(
            **scope,
            expected_revision=initial["revision"],
            override=override,
            read_roots=[str(missing)],
            write_roots=[],
        ).value
        assert revoked["read_roots"] == [str(missing)] and revoked["write_roots"] == []
        assert revoked["override"] == override and revoked["next_start"] is None
        assert revoked["problem"]["code"] == "WORKSPACE_UNAVAILABLE"


def test_workspace_scope_default_and_atomic_detach(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    one, two = allowed / "one", allowed / "two"
    one.mkdir()
    two.mkdir()
    note = one / "note.txt"
    note.write_text("保留")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = allowed / "escape"
    link.symlink_to(outside, target_is_directory=True)
    path = tmp_path / "project.sqlite3"

    with open_database(path) as db:
        projects = Projects(db)
        workspaces = Workspaces(db, protected=[str(outside)])
        first = projects.create("caller", request_id="p1", name="项目甲").value["project_id"]
        second = projects.create("caller", request_id="p2", name="项目乙").value["project_id"]
        with pytest.raises(SubjectError) as denied:
            workspaces.attach(
                "caller",
                request_id="escape",
                project_id=first,
                expected_revision=0,
                name="越界",
                path=str(link),
            )
        assert denied.value.code == "ACCESS_DENIED"
        args = {
            "project_id": first,
            "request_id": "one",
            "expected_revision": 0,
            "name": "甲",
            "path": str(one),
        }
        main = workspaces.attach("caller", **args).value
        assert main["is_default"] and not workspaces.attach("caller", **args).changed
        other = workspaces.attach(
            "caller",
            request_id="two",
            project_id=first,
            expected_revision=1,
            name="乙",
            path=str(two),
        ).value
        assert not other["is_default"]
        with pytest.raises(SubjectError, match="没有该 Workspace"):
            workspaces.get(project_id=second, workspace_id=main["workspace_id"])
        shared = workspaces.attach(
            "caller",
            request_id="share",
            project_id=second,
            expected_revision=0,
            name="共享",
            path=str(one),
        ).value
        assert shared["workspace_id"] != main["workspace_id"] and shared["is_default"]
        with pytest.raises(SubjectError, match="没有该 Workspace"):
            workspaces.get(project_id=second, workspace_id=main["workspace_id"])

        with closing(sqlite3.connect(path.parent / "projects" / first / FILE)) as writer:
            writer.execute("""
                CREATE TRIGGER reject_default BEFORE UPDATE ON mounts
                WHEN NEW.is_default = 1 BEGIN SELECT RAISE(ABORT, 'reject default'); END
            """)
            with pytest.raises(sqlite3.IntegrityError, match="reject default"):
                workspaces.detach(
                    project_id=first,
                    workspace_id=main["workspace_id"],
                    replacement_id=other["workspace_id"],
                    expected_revision=2,
                )
            assert workspaces.get(project_id=first, workspace_id=main["workspace_id"])["is_default"]
            assert workspaces.list(project_id=first)["revision"] == 2
            writer.execute("DROP TRIGGER reject_default")
        workspaces.detach(
            project_id=first,
            workspace_id=main["workspace_id"],
            replacement_id=other["workspace_id"],
            expected_revision=2,
        )
        assert note.read_text() == "保留"
    with open_database(path) as db:
        workspaces = Workspaces(db, protected=[str(outside)])
        two.rmdir()
        [mounted] = workspaces.list(project_id=first)["items"]
        assert mounted["is_default"] and not mounted["available"]
        workspaces.detach(
            project_id=first,
            workspace_id=other["workspace_id"],
            replacement_id=None,
            expected_revision=3,
        )
        assert workspaces.list(project_id=first)["items"] == []
        assert workspaces.get(project_id=second, workspace_id=shared["workspace_id"])["available"]


def test_legacy_workspace_import_preserves_identity_revision_and_replay(tmp_path):
    path = tmp_path / "data" / "project.sqlite3"
    directory = tmp_path / "working"
    directory.mkdir()
    workspace_id = "a" * 32
    with open_database(path) as db:
        project = Projects(db).create("caller", request_id="project", name="旧项目").value
        project_id = project["project_id"]
        args = {
            "project_id": project_id,
            "path": str(directory),
            "name": "旧工作区",
            "expected_revision": 0,
        }
        old = {
            "project_id": project_id,
            "workspace_id": workspace_id,
            "path": str(directory),
            "name": args["name"],
            "is_default": True,
            "available": True,
            "revision": 1,
        }
        db.execute("INSERT INTO workspaces VALUES (?, ?)", (workspace_id, str(directory)))
        db.execute(
            "INSERT INTO project_workspaces VALUES (?, ?, ?, 1)",
            (project_id, workspace_id, args["name"]),
        )
        db.execute("UPDATE projects SET workspace_revision = 1 WHERE project_id = ?", (project_id,))
        once(db, "caller", "workspace_attach", "old", args, lambda: old)
    with open_database(path) as db:
        workspaces = Workspaces(db)
        assert workspaces.get(project_id=project_id, workspace_id=workspace_id) == {
            **old,
            "read_only": False,
            "direct_create": False,
        }
        replay = workspaces.attach("caller", request_id="old", **args)
        assert replay.value == old and not replay.changed
        assert (path.parent / "projects" / project_id / FILE).is_file()
        workspaces.detach(
            project_id=project_id,
            workspace_id=workspace_id,
            expected_revision=1,
            replacement_id=None,
        )
    with open_database(path) as db:
        assert db.execute("SELECT count(*) FROM project_workspaces").fetchone()[0] == 1
        assert Workspaces(db).list(project_id=project_id) == {
            "items": [],
            "next_cursor": None,
            "revision": 2,
        }
