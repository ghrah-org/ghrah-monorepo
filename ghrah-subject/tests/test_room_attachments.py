"""Room 附件分块、取消、归属和重启回读。"""

import base64

import pytest
from ghrah_subject.projects import Projects
from ghrah_subject.room_attachments import CHUNK_BYTES, RoomAttachments
from ghrah_subject.rooms import Rooms
from ghrah_subject.storage import SubjectError, open_database


def test_room_attachment_roundtrip_and_scope_after_reopen(tmp_path):
    path = tmp_path / "project.sqlite3"
    file = (b"room attachment content\n" * 2000) + b"last"
    with open_database(path) as db:
        project = Projects(db).create("observer", request_id="project", name="项目").value
        project_id = project["project_id"]
        rooms = Rooms(db)
        room_id = rooms.create(
            "observer", project_id=project_id, request_id="room", name="讨论"
        ).value["room_id"]
        second = rooms.create(
            "observer", project_id=project_id, request_id="second", name="另外"
        ).value["room_id"]
        attachments = RoomAttachments(db, tmp_path)
        scope = {"project_id": project_id, "room_id": room_id}
        token = attachments.reserve(**scope).value["upload_token"]
        attachments.begin(upload_token=token, filename="说明.txt")
        with pytest.raises(SubjectError, match="编码无效"):
            attachments.append(upload_id=token, data="$")
        for offset in range(0, len(file), CHUNK_BYTES):
            attachments.append(
                upload_id=token, data=base64.b64encode(file[offset : offset + CHUNK_BYTES]).decode()
            )
        record = attachments.finish(upload_id=token).value
        assert not attachments.abort(upload_id=token).changed
        assert attachments.describe(**scope, attachment_id=token) == record
        assert record == {
            "attachment_id": token,
            "filename": "说明.txt",
            "mime": "application/octet-stream",
            "size": len(file),
        }
        with pytest.raises(SubjectError, match="不存在"):
            attachments.read(project_id=project_id, room_id=second, attachment_id=token)
        with pytest.raises(SubjectError, match="不存在"):
            attachments.content(project_id=project_id, room_id=second, attachment_id=token)
        abandoned = attachments.reserve(**scope).value["upload_token"]
        attachments.begin(upload_token=abandoned, filename="取消.txt")
        assert attachments.abort(upload_id=abandoned).changed
        with pytest.raises(SubjectError, match="过期"):
            attachments.finish(upload_id=abandoned)
        rooms.archive(**scope, expected_revision=0)
        with pytest.raises(SubjectError, match="已归档"):
            attachments.reserve(**scope)
        attachments.close()
    with open_database(path) as db:
        attachments = RoomAttachments(db, tmp_path)
        metadata, chunks = attachments.content(**scope, attachment_id=token)
        assert (
            metadata == record == attachments.read(**scope, attachment_id=token, metadata_only=True)
        )
        assert list(chunks) == [file[:CHUNK_BYTES], file[CHUNK_BYTES:]]
        first = attachments.read(**scope, attachment_id=token)
        second = attachments.read(**scope, attachment_id=token, offset=first["next_offset"])
        assert second["next_offset"] is None
        assert base64.b64decode(first["data"]) + base64.b64decode(second["data"]) == file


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
