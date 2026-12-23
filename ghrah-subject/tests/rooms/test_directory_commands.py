"""目录命令在内存和 SQLite 上遵守同一套修订与回执规则。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from ghrah_subject.bootstrap.rooms import room_commands
from ghrah_subject.entity.common import StorageError, SubjectError
from ghrah_subject.entity.room_directory import (
    RoomArchiveInputDTO,
    RoomCreateInputDTO,
    RoomReceipt,
    RoomRecord,
    RoomRestoreInputDTO,
    RoomUpdateInputDTO,
)
from ghrah_subject.projects import Projects
from ghrah_subject.service.room_directory.commands import RoomDirectoryCommands
from ghrah_subject.storage import open_database
from jsonschema import Draft202012Validator

from .conftest import Sample
from .host import SubjectHarness

SCHEMAS = Path(__file__).resolve().parents[2] / "protocol/subject/project"


class Memory:
    """内存端口只保存事实并模拟事务，资格判断由被测服务执行。"""

    def __init__(self, sample: Sample) -> None:
        self.projects = {sample.project: False, sample.foreign: False}
        self.rooms = {}
        self.receipts = {}
        self.writing = False

    @contextmanager
    def transaction(self) -> Iterator[Memory]:
        """失败时恢复整组不可变记录。"""
        assert not self.writing
        before = self.rooms.copy(), self.receipts.copy()
        self.writing = True
        try:
            yield self
        except BaseException:
            self.rooms, self.receipts = before
            raise
        finally:
            self.writing = False

    def receipt(self, principal: str, request_id: str) -> RoomReceipt | None:
        """按调用者隔离创建回执。"""
        assert self.writing
        return self.receipts.get((principal, request_id))

    def project_archived(self, project_id: str) -> bool:
        """只在事务内读取项目。"""
        assert self.writing
        if project_id not in self.projects:
            raise SubjectError("NOT_FOUND", "项目不存在")
        return self.projects[project_id]

    def current(self, project_id: str, room_id: str) -> RoomRecord | None:
        """按组合身份定位室。"""
        assert self.writing
        return self.rooms.get((project_id, room_id))

    def insert(self, room: RoomRecord) -> None:
        """保存新室。"""
        key = room.project_id, room.room_id
        assert self.writing and key not in self.rooms
        self.rooms[key] = room

    def remember(self, principal: str, receipt: RoomReceipt) -> None:
        """只允许首次登记。"""
        key = principal, receipt.request.request_id
        assert self.writing and key not in self.receipts
        self.receipts[key] = receipt

    def change(self, previous: RoomRecord, updated: RoomRecord) -> bool:
        """核对期望的修改前记录。"""
        key = previous.project_id, previous.room_id
        assert self.writing and self.rooms[key] == previous
        self.rooms[key] = updated
        return True


@pytest.fixture(params=["memory", "sqlite"])
def directory_commands(request, sample: Sample) -> Iterator:
    """两种实现都只给业务测试提供命令和归档项目的入口。"""
    if request.param == "memory":
        store = Memory(sample)
        ids = iter(("1" * 32, "2" * 32))
        yield (
            RoomDirectoryCommands(store, lambda: next(ids)),
            lambda: store.projects.update({sample.project: True}),
        )
    else:
        with open_database(sample.path) as db:
            yield (
                room_commands(db),
                lambda: Projects(db).archive(project_id=sample.project, expected_revision=0),
            )
            assert not db.in_transaction


@contextmanager
def _reject(code: str) -> Iterator[None]:
    with pytest.raises(SubjectError) as exc:
        yield
    assert exc.value.code == code


def test_initial_receipt_survives_all_changes(directory_commands, sample: Sample) -> None:
    """归档后旧号仍返回修订零，新号须检查项目。"""
    commands, archive_project = directory_commands
    request = RoomCreateInputDTO(sample.project, "meeting", "  讨论  ")
    created = commands.create("owner", request)
    key = created.value.room_id
    assert created.changed and created.value == RoomRecord(key, sample.project, "讨论", False, 0)
    other = commands.create("other", request)
    assert other.changed and other.value.room_id != key
    renamed = commands.update(RoomUpdateInputDTO(sample.project, key, 0, "  新名称  "))
    assert renamed.changed and renamed.value == replace(created.value, name="新名称", revision=1)
    archived = commands.archive(RoomArchiveInputDTO(sample.project, key, 1))
    assert archived.changed and archived.value == replace(renamed.value, archived=True, revision=2)
    archive_project()
    assert commands.create("owner", replace(request, name="讨论")) == replace(
        created, changed=False
    )
    for changed in (replace(request, name="另一室"), replace(request, project_id=sample.foreign)):
        with _reject("IDEMPOTENCY_CONFLICT"):
            commands.create("owner", changed)
    with _reject("PROJECT_ARCHIVED"):
        commands.create("owner", replace(request, request_id="new"))
    with _reject("PROJECT_ARCHIVED"):
        commands.restore(RoomRestoreInputDTO(sample.project, key, 2))


def test_revision_precedes_noop_and_archived_state(directory_commands, sample: Sample) -> None:
    """所有动作都先检查归属和原修订，再决定是否需要改变状态。"""
    commands, _ = directory_commands
    created = commands.create("user", RoomCreateInputDTO(sample.project, "new", "甲")).value
    scope = sample.project, created.room_id
    update = RoomUpdateInputDTO(*scope, 0, " 甲 ")
    archive = RoomArchiveInputDTO(*scope, 0)
    restore = RoomRestoreInputDTO(*scope, 0)
    assert not commands.update(update).changed and not commands.restore(restore).changed
    for run, dto in (
        (commands.update, update),
        (commands.archive, archive),
        (commands.restore, restore),
    ):
        with _reject("NOT_FOUND"):
            run(replace(dto, project_id=sample.foreign))
        for invalid in (False, -1, 0.0):
            with _reject("INVALID_ARGUMENT"):
                run(replace(dto, expected_revision=invalid))
    assert commands.archive(archive).value.revision == 1
    with _reject("REVISION_CONFLICT"):
        commands.archive(archive)
    with _reject("REVISION_CONFLICT"):
        commands.update(update)
    with _reject("ROOM_ARCHIVED"):
        commands.update(replace(update, expected_revision=1))
    assert not commands.archive(replace(archive, expected_revision=1)).changed
    restored = commands.restore(replace(restore, expected_revision=1))
    assert restored.changed and restored.value == replace(created, revision=2)
    with _reject("REVISION_CONFLICT"):
        commands.restore(restore)
    assert not commands.restore(replace(restore, expected_revision=2)).changed


def test_invalid_requests_do_not_consume_an_identity(directory_commands, sample: Sample) -> None:
    """验证编号、主体、名称 UTF-8 边界和项目存在性。"""
    commands, _ = directory_commands
    request = RoomCreateInputDTO(sample.project, "A_b-0" * 25, " 中" + "中" * 52 + "x ")
    for principal in ("", " "):
        with _reject("ACCESS_DENIED"):
            commands.create(principal, request)
    for bad in ("", " x", "a" * 129, "中"):
        with _reject("INVALID_ARGUMENT"):
            commands.create("owner", replace(request, request_id=bad))
    for bad in ("", "  ", "a\0b", "中" * 53 + "xx"):
        with _reject("INVALID_ARGUMENT"):
            commands.create("owner", replace(request, name=bad))
    with _reject("NOT_FOUND"):
        commands.create("owner", replace(request, project_id="0" * 32))
    first = commands.create("owner", request)
    assert len(first.value.name.encode()) == 160
    with _reject("INVALID_ARGUMENT"):
        commands.update(RoomUpdateInputDTO(sample.project, first.value.room_id, 0, "中" * 54))


@pytest.mark.parametrize("action", ["room_update", "room_archive", "room_restore"])
def test_failed_condition_rechecks_state_and_rolls_back(sample: Sample, action: str) -> None:
    """用触发器制造条件落空，核对原修订和回滚后的真实状态。"""
    with open_database(sample.path) as db:
        if action == "room_restore":
            db.execute("UPDATE rooms SET archived=1 WHERE room_id=?", (sample.room,))
        db.execute("""CREATE TEMP TRIGGER conflict BEFORE UPDATE ON rooms
                      WHEN NEW.revision=1 BEGIN
                        UPDATE rooms SET revision=2 WHERE room_id=OLD.room_id;
                        SELECT RAISE(IGNORE);
                      END""")
        commands = room_commands(db)
        run, body = {
            "room_update": (
                commands.update,
                RoomUpdateInputDTO(**sample.scope, expected_revision=0, name="改名"),
            ),
            "room_archive": (
                commands.archive,
                RoomArchiveInputDTO(**sample.scope, expected_revision=0),
            ),
            "room_restore": (
                commands.restore,
                RoomRestoreInputDTO(**sample.scope, expected_revision=0),
            ),
        }[action]
        trace = []
        db.set_trace_callback(trace.append)
        with _reject("REVISION_CONFLICT"):
            run(body)
        db.set_trace_callback(None)
        updates = [s for s in trace if s.startswith("UPDATE rooms SET")]
        assert updates and all(
            "project_id=" in s and "room_id=" in s and "AND revision=0" in s for s in updates
        )
        assert trace[0] == "BEGIN IMMEDIATE" and trace[-1] == "ROLLBACK"
        assert not db.in_transaction
        row = db.execute(
            "SELECT name,archived,revision FROM rooms WHERE room_id=?", (sample.room,)
        ).fetchone()
        assert tuple(row) == ("甲室", int(action == "room_restore"), 0)
        db.execute("DROP TRIGGER conflict")
        db.execute(
            "CREATE TEMP TRIGGER suppress BEFORE UPDATE ON rooms BEGIN SELECT RAISE(IGNORE); END"
        )
        with pytest.raises(StorageError):
            run(body)


async def test_directory_command_contracts_and_effects(
    host: SubjectHarness, sample: Sample
) -> None:
    """真实入口核对协议、回包和重复写入的效果。"""
    async with host.running(basic=True):
        scope = {"project_id": sample.project}
        for revision, (action, extra) in enumerate(
            (
                ("room_create", {"name": "目录", "request_id": "new"}),
                ("room_update", {"name": "更新"}),
                ("room_archive", {}),
                ("room_restore", {}),
            )
        ):
            body = {**scope, **extra}
            if revision:
                body["expected_revision"] = revision - 1
            spec = yaml.safe_load((SCHEMAS / f"{action}.yaml").read_text())
            assert spec["kind"] == "command"
            result = await host.request(action, body, changed=True, revision=int(bool(revision)))
            assert result["revision"] == revision
            for key, record in (("input", body), ("input", spec["example"]), ("output", result)):
                Draft202012Validator.check_schema(spec[key])
                Draft202012Validator(spec[key]).validate(record)
            assert set(result) == {"name", "room_id", "project_id", "archived", "revision"}
            scope["room_id"] = result["room_id"]
            if revision:
                for invalid in (False, -1, None):
                    await host.request(
                        action, {**body, "expected_revision": invalid}, error="INVALID_ARGUMENT"
                    )
                await host.request(action, body, error="REVISION_CONFLICT")
                body["expected_revision"] = revision
            assert await host.request(action, body) == result
            await host.request(action, {**body, "changed": False}, error="INVALID_ARGUMENT")


async def test_archive_is_local_to_directory(host: SubjectHarness, sample: Sample) -> None:
    """归档与恢复不移动投递、成员、Agent 或聊天历史。"""
    async with host.running():
        await host.join()
        await host.request(
            "room_chat_send",
            {**sample.target, "client_request_id": "prior", "text": "保留"},
            calls=["room_message_append"],
            changed=True,
        )

        def related():
            return [
                host.rows(f"SELECT * FROM {table}")
                for table in ("room_members", "project_agents", "room_turns")
            ]

        before = related()
        for rev, action in enumerate(("room_archive", "room_restore"), start=1):
            await host.request(
                action, {**sample.scope, "expected_revision": rev}, revision=1, changed=True
            )
            assert related() == before
            history = await host.request(
                "room_chat_read", sample.scope, calls=["room_transcript_read"]
            )
            assert history["read_only"] is (action == "room_archive")
            assert [turn["text"] for turn in history["turns"]] == ["保留"]
