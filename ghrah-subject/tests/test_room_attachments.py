"""附件只读分块、归属及版本 15 历史兼容。"""

import base64
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.bootstrap.rooms import attachment_commands, room_commands
from ghrah_subject.entity.room_attachments import (
    CHUNK_BYTES,
    Attachment,
    RoomAttachmentAppendInputDTO,
    RoomAttachmentBeginInputDTO,
    RoomAttachmentFinishInputDTO,
    RoomAttachmentReadInputDTO,
    RoomAttachmentReserveInputDTO,
)
from ghrah_subject.entity.room_directory import RoomArchiveInputDTO, RoomCreateInputDTO
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database


def test_room_attachment_roundtrip_and_scope_after_reopen(tmp_path: Path) -> None:
    """只有成品可读。归档并重开后，原室仍能只读访问新旧成品。"""
    path = tmp_path / "project.sqlite3"
    data = b"room attachment content\n" * 2000 + b"last"
    with open_database(path) as db:
        project, foreign = (
            Projects(db).create("observer", request_id=name, name=name).value["project_id"]
            for name in ("one", "two")
        )
        rooms = room_commands(db)
        room, other = (
            rooms.create("observer", RoomCreateInputDTO(project, name, name)).value.room_id
            for name in ("one", "two")
        )
        db.execute("ALTER TABLE room_attachments ADD COLUMN private_probe TEXT DEFAULT 'hidden'")
        old = "f" * 32
        db.execute(
            """INSERT INTO room_attachments
                     (attachment_id,project_id,room_id,filename,mime,size,content)
                     VALUES(?,?,?,'旧.txt','application/octet-stream',3,?)""",
            (old, project, room, b"abc"),
        )
        reads = room_queries(db).attachments
        with closing(attachment_commands(db, tmp_path)) as uploads:
            key = uploads.reserve(RoomAttachmentReserveInputDTO(project, room)).value.upload_token
            uploads.begin(RoomAttachmentBeginInputDTO(key, " 说明.txt "))
            with pytest.raises(SubjectError, match="编码无效"):
                uploads.append(RoomAttachmentAppendInputDTO(key, "$"))
            for start in range(0, len(data), CHUNK_BYTES):
                uploads.append(
                    RoomAttachmentAppendInputDTO(
                        key, base64.b64encode(data[start : start + CHUNK_BYTES]).decode()
                    )
                )
            with pytest.raises(SubjectError, match="不存在"):
                reads.describe(project, room, key)
            result = uploads.finish(RoomAttachmentFinishInputDTO(key))
            assert result.changed and result.value == Attachment(
                key, "说明.txt", "application/octet-stream", len(data)
            )
            rooms.archive(RoomArchiveInputDTO(project, room, 0))
            Projects(db).archive(project_id=project, expected_revision=0)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 15
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)) as db:
        reads = room_queries(db).attachments
        before = tuple(db.iterdump())
        entries = set(tmp_path.iterdir())
        trace = []
        db.set_trace_callback(trace.append)
        assert reads.read(RoomAttachmentReadInputDTO(project, room, old)).data == "YWJj"
        for p, r in [(foreign, room), (project, other)]:
            with pytest.raises(SubjectError) as error:
                reads.read(RoomAttachmentReadInputDTO(p, r, key))
            assert error.value.code == "NOT_FOUND"
        for offset in [False, -1, len(data), len(data) + 1]:
            with pytest.raises(SubjectError, match="偏移"):
                reads.read(RoomAttachmentReadInputDTO(project, room, key, offset))
        start = len(trace)
        metadata, chunks = reads.content(project, room, key)
        assert (
            metadata
            == result.value
            == reads.read(RoomAttachmentReadInputDTO(project, room, key, metadata_only=True))
        )
        assert not any("substr" in sql.lower() for sql in trace[start:])
        assert list(chunks) == [data[:CHUNK_BYTES], data[CHUNK_BYTES:]]
        with pytest.raises(SubjectError, match="偏移"):
            reads.read(RoomAttachmentReadInputDTO(project, room, key, 1, True))
        with pytest.raises(SubjectError, match="不存在"):
            reads.content(project, other, key)
        first = reads.read(RoomAttachmentReadInputDTO(project, room, key))
        assert first.offset == 0 and first.next_offset == CHUNK_BYTES
        last = reads.read(RoomAttachmentReadInputDTO(project, room, key, CHUNK_BYTES))
        assert last.offset == CHUNK_BYTES and last.next_offset is None
        assert base64.b64decode(first.data) + base64.b64decode(last.data) == data
        assert (
            reads.read(RoomAttachmentReadInputDTO(project, room, key, len(data) - 1)).next_offset
            is None
        )
        db.set_trace_callback(None)
        assert trace and all(
            sql.startswith("SELECT ")
            and "project_id=" in sql
            and "room_id=" in sql
            and "attachment_id=" in sql
            for sql in trace
        )
        assert db.total_changes == 0 and tuple(db.iterdump()) == before
        assert entries == set(tmp_path.iterdir())


async def test_model_download_falls_back_only_when_unsupported():
    from unittest.mock import MagicMock

    from ghrah_kernel.client import RemoteError
    from ghrah_kernel.protocol import ErrorRecord
    from ghrah_subject.agent_runtime.model_assets import download_asset

    caller = MagicMock()
    channel = caller.download.return_value
    channel.__aenter__.side_effect = RemoteError(ErrorRecord("NOT_SUPPORTED", "不支持通道"))
    assert await download_asset(caller, "token", "attachment") is None
    channel.__aenter__.side_effect = RemoteError(ErrorRecord("ACCESS_DENIED", "拒绝访问"))
    with pytest.raises(RemoteError) as denied:
        await download_asset(caller, "token", "attachment")
    assert denied.value.code == "ACCESS_DENIED"
