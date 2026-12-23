"""临时流、成品提交和独立读取的生命周期与故障边界。"""

import sqlite3
from base64 import b64decode, b64encode
from collections.abc import Iterator
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
import yaml
from ghrah_subject.adapters import temporary_uploads
from ghrah_subject.adapters.temporary_uploads import TemporaryUpload
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.bootstrap.rooms import attachment_commands
from ghrah_subject.entity.common import StorageError, SubjectError
from ghrah_subject.entity.room_attachments import (
    CHUNK_BYTES,
    MAX_BYTES,
    MAX_RESERVATIONS,
    RESERVATION_SECONDS,
    Attachment,
    RoomState,
)
from ghrah_subject.entity.room_attachments import (
    RoomAttachmentAbortInputDTO as Abort,
)
from ghrah_subject.entity.room_attachments import (
    RoomAttachmentAppendInputDTO as Append,
)
from ghrah_subject.entity.room_attachments import (
    RoomAttachmentBeginInputDTO as Begin,
)
from ghrah_subject.entity.room_attachments import (
    RoomAttachmentFinishInputDTO as Finish,
)
from ghrah_subject.entity.room_attachments import (
    RoomAttachmentReadInputDTO as Read,
)
from ghrah_subject.entity.room_attachments import (
    RoomAttachmentReserveInputDTO as Reserve,
)
from ghrah_subject.service.room_attachments.commands import RoomAttachmentCommands
from ghrah_subject.service.room_attachments.queries import RoomAttachmentQueries
from ghrah_subject.storage import open_database
from jsonschema import Draft202012Validator

from .conftest import Sample
from .host import SubjectHarness

SCHEMAS = Path(__file__).resolve().parents[2] / "protocol/subject/project"


class Memory:
    """仅模拟两个持久化端口，业务决策由服务作出。"""

    def __init__(self) -> None:
        self.records = {}
        self.writing = False

    def state(self, project_id: str, room_id: str) -> RoomState:
        """测试项目与室均处于可写状态。"""
        return RoomState(False, False)

    @contextmanager
    def transaction(self) -> Iterator[Memory]:
        """提交或撤销本次成品。"""
        assert not self.writing
        self.writing = True
        before = self.records.copy()
        try:
            yield self
        except BaseException:
            self.records = before
            raise
        finally:
            self.writing = False

    def insert(self, project_id: str, room_id: str, attachment: Attachment, content: bytes) -> None:
        """写入只允许发生在事务内。"""
        assert self.writing
        self.records[project_id, room_id, attachment.attachment_id] = (attachment, content)

    def describe(self, project_id: str, room_id: str, attachment_id: str) -> Attachment | None:
        """元数据与临时流隔离。"""
        return self.records.get((project_id, room_id, attachment_id), (None, None))[0]

    def block(
        self, project_id: str, room_id: str, attachment_id: str, offset: int, count: int
    ) -> bytes:
        """按完整归属读取字节。"""
        return self.records[project_id, room_id, attachment_id][1][offset : offset + count]


def _begin(commands: RoomAttachmentCommands, sample: Sample) -> str:
    key = commands.reserve(Reserve(**sample.scope)).value.upload_token
    assert commands.begin(Begin(key, "附件.txt")).value.upload_id == key
    return key


@contextmanager
def _reject(code: str) -> Iterator[None]:
    with pytest.raises(SubjectError) as exc:
        yield
    assert exc.value.code == code


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_limits_cancel_and_round_trip(sample: Sample, backend: str) -> None:
    """恰好 8 MiB 的成品可读，越界块不改变累计长度。"""
    with open_database(sample.path) as db:
        if backend == "memory":
            store = Memory()
            commands = RoomAttachmentCommands(
                store, lambda: TemporaryUpload(BytesIO()), lambda: 0, lambda: uuid4().hex
            )
            reads = RoomAttachmentQueries(store)
        else:
            commands = attachment_commands(db, sample.path.parent)
            reads = room_queries(db).attachments
        with closing(commands):
            key = commands.reserve(Reserve(**sample.scope)).value.upload_token
            with _reject("INVALID_ARGUMENT"):
                commands.append(Append(key, "YQ=="))
            for name in ("", "..", "a/b", "a\\b", "a\nb", "文" * 86):
                with _reject("INVALID_ARGUMENT"):
                    commands.begin(Begin(key, name))
            commands.begin(Begin(key, "文" * 85))
            with _reject("CONFLICT"):
                commands.begin(Begin(key, "另一个文件"))
            with _reject("INVALID_ARGUMENT"):
                commands.finish(Finish(key))
            assert not commands.abort(Abort(key)).changed
            key = _begin(commands, sample)
            assert commands.abort(Abort(key)).changed
            assert not commands.abort(Abort(key)).changed
            with _reject("NOT_FOUND"):
                commands.finish(Finish(key))
            key = _begin(commands, sample)
            for bad in ("", "#", "分块", b64encode(b"a" * (CHUNK_BYTES + 1)).decode()):
                with _reject("INVALID_ARGUMENT"):
                    commands.append(Append(key, bad))
            data = bytes(range(256)) * (MAX_BYTES // 256)
            for offset in range(0, len(data), CHUNK_BYTES):
                value = b64encode(data[offset : offset + CHUNK_BYTES]).decode()
                assert commands.append(Append(key, value)).value.size == offset + CHUNK_BYTES
            with _reject("TOO_LARGE"):
                commands.append(Append(key, "YQ=="))
            with _reject("NOT_FOUND"):
                reads.describe(sample.project, sample.room, key)
            assert commands.finish(Finish(key)).value.size == MAX_BYTES
            with _reject("NOT_FOUND"):
                commands.finish(Finish(key))
            assert not commands.abort(Abort(key)).changed
            for offset in range(0, len(data), CHUNK_BYTES):
                part = reads.read(Read(**sample.scope, attachment_id=key, offset=offset))
                assert part.next_offset == (
                    offset + CHUNK_BYTES if offset + CHUNK_BYTES < MAX_BYTES else None
                )
                assert b64decode(part.data, validate=True) == data[offset : offset + CHUNK_BYTES]


@pytest.mark.parametrize(
    ("prefix", "mime"),
    [
        (b"\x89PNG\r\n\x1a\n0000IHDR", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"GIF89a", "image/gif"),
        (b"RIFF0000WEBP", "image/webp"),
        (b"not an image", "application/octet-stream"),
    ],
)
def test_mime_comes_from_bytes(sample: Sample, prefix: bytes, mime: str) -> None:
    """文件名不参与内容类型判定。"""
    with (
        open_database(sample.path) as db,
        closing(attachment_commands(db, sample.path.parent)) as uploads,
    ):
        key = _begin(uploads, sample)
        uploads.append(Append(key, b64encode(prefix).decode()))
        assert uploads.finish(Finish(key)).value.mime == mime


def test_reservation_quota_expiry_and_read_isolation(sample: Sample) -> None:
    """只有写动作和宿主清理任务释放过期流，读取不碰临时文件。"""
    assert (MAX_RESERVATIONS, RESERVATION_SECONDS) == (64, 300)
    with (
        open_database(sample.path) as db,
        closing(attachment_commands(db, sample.path.parent)) as uploads,
    ):
        now = 0
        uploads.clock = lambda: now
        reads = room_queries(db).attachments
        saved = _begin(uploads, sample)
        uploads.append(Append(saved, "YWJj"))
        uploads.finish(Finish(saved))
        streams = []

        def opening() -> TemporaryUpload:
            stream = TemporaryUpload.open(sample.path.parent)
            streams.append(stream.stream)
            return stream

        uploads.open_stream = opening
        reserved = [uploads.reserve(Reserve(**sample.scope)).value.upload_token for _ in range(64)]
        assert not streams
        with _reject("BUSY"):
            uploads.reserve(Reserve(**sample.scope))
        for token in reserved[:2]:
            uploads.begin(Begin(token, "文件"))
        now = 299
        uploads.append(Append(reserved[1], "YQ=="))
        now = 300
        assert reads.read(Read(**sample.scope, attachment_id=saved)).data == "YWJj"
        assert not any(s.closed for s in streams)
        with _reject("NOT_FOUND"):
            uploads.append(Append(reserved[0], "YQ=="))
        assert streams[0].closed and not streams[1].closed
        uploads.expire()
        with _reject("NOT_FOUND"):
            uploads.begin(Begin(reserved[2], "已过期"))
        _begin(uploads, sample)
        now = 599
        uploads.expire()
        assert streams[1].closed and not streams[2].closed
    assert all(s.closed for s in streams)


@pytest.mark.parametrize("fault", ["open", "write", "short", "read", "truncated"])
def test_temporary_failure_consumes_stream(
    sample: Sample, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """磁盘异常和短写均不得产生可继续使用的半份上传。"""
    stream = Mock()
    if fault == "short":
        stream.write.return_value = 1
    elif fault == "write":
        stream.write.side_effect = OSError("write")
    else:
        stream.write.return_value = 3
    if fault == "read":
        stream.read.side_effect = OSError("read")
    stream.read.return_value = b"ab"
    factory = Mock(return_value=stream)
    if fault == "open":
        factory.side_effect = OSError("open")
    monkeypatch.setattr(temporary_uploads, "TemporaryFile", factory)
    with (
        open_database(sample.path) as db,
        closing(attachment_commands(db, sample.path.parent)) as uploads,
    ):
        key = uploads.reserve(Reserve(**sample.scope)).value.upload_token
        with pytest.raises(StorageError):
            uploads.begin(Begin(key, "附件"))
            uploads.append(Append(key, "YWJj"))
            uploads.finish(Finish(key))
        assert not uploads.abort(Abort(key)).changed
        if fault != "open":
            stream.close.assert_called_once()
        assert not db.execute("SELECT 1 FROM room_attachments").fetchall()


@pytest.mark.parametrize("fault", ["ignored", "after_insert", "commit"])
def test_commit_failure_releases_file_and_rolls_back(sample: Sample, fault: str) -> None:
    """条件落空、写后失败、拒绝提交都回滚并撤回令牌。"""
    with (
        open_database(sample.path) as db,
        closing(attachment_commands(db, sample.path.parent)) as uploads,
    ):
        stream = TemporaryUpload.open(sample.path.parent)
        uploads.open_stream = lambda: stream
        key = _begin(uploads, sample)
        uploads.append(Append(key, "YWJj"))
        before = tuple(db.iterdump())
        if fault == "commit":

            def authorize(op, arg, *_):
                if op == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(authorize)
        else:
            timing, action = (
                ("BEFORE", "IGNORE") if fault == "ignored" else ("AFTER", "ABORT, 'fault'")
            )
            db.execute(f"""CREATE TEMP TRIGGER fail {timing} INSERT ON room_attachments
                        BEGIN SELECT RAISE({action}); END""")
        trace = []
        db.set_trace_callback(trace.append)
        with pytest.raises(StorageError):
            uploads.finish(Finish(key))
        db.set_trace_callback(None)
        db.set_authorizer(None)
        assert stream.stream.closed and not db.in_transaction
        assert trace.count("BEGIN IMMEDIATE") == 1 and trace[-1] == "ROLLBACK"
        assert "FROM rooms" in trace[trace.index("BEGIN IMMEDIATE") + 1]
        with _reject("NOT_FOUND"):
            uploads.finish(Finish(key))
        assert tuple(db.iterdump()) == before
    with open_database(sample.path) as db:
        assert tuple(db.iterdump()) == before
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("target", ["project", "room"])
@pytest.mark.parametrize("timing", ["before_begin", "during_finish"])
def test_rechecks_archive_before_start_and_inside_commit(
    sample: Sample, target: str, timing: str
) -> None:
    """另一连接在临时内容准备完成时归档，锁内必须重读原室资格。"""
    with (
        open_database(sample.path) as db,
        closing(attachment_commands(db, sample.path.parent)) as uploads,
    ):

        def archive() -> None:
            assert not db.in_transaction
            with closing(sqlite3.connect(sample.path, isolation_level=None)) as other:
                if target == "room":
                    other.execute(
                        "UPDATE rooms SET archived=1, revision=revision+1 WHERE room_id=?",
                        (sample.room,),
                    )
                else:
                    other.execute(
                        "UPDATE projects SET archived=1, revision=revision+1 WHERE project_id=?",
                        (sample.project,),
                    )

        key = uploads.reserve(Reserve(**sample.scope)).value.upload_token
        error = "ROOM_READ_ONLY" if target == "room" else "PROJECT_ARCHIVED"
        if timing == "before_begin":
            archive()
            uploads.open_stream = Mock(side_effect=AssertionError("不能打开临时流"))
            with _reject(error):
                uploads.begin(Begin(key, "文件"))
        else:
            stream = TemporaryUpload.open(sample.path.parent)
            wrapper = Mock(wraps=stream)

            def content(size: int) -> bytes:
                data = stream.content(size)
                archive()
                return data

            wrapper.content.side_effect = content
            uploads.open_stream = lambda: wrapper
            uploads.begin(Begin(key, "文件"))
            uploads.append(Append(key, "YWJj"))
            with _reject(error):
                uploads.finish(Finish(key))
            assert stream.stream.closed
        assert not db.in_transaction and not db.execute("SELECT 1 FROM room_attachments").fetchall()


async def test_schema_bindings_and_no_retarget(host: SubjectHarness, sample: Sample) -> None:
    """六个动作各自只有一行路由，后续步骤不能携带归属或内部状态。"""
    async with host.running():

        async def invoke(step: str, body: dict, changed: bool = True) -> dict:
            action = "room_attachment_" + step
            spec = yaml.safe_load((SCHEMAS / f"{action}.yaml").read_text())
            assert spec["kind"] == ("query" if step == "read" else "command")
            if step in ("append", "finish", "abort"):
                [binding] = spec["http"]
                assert binding["step"] == step and binding["action"] == "room_attachment_begin"
            if step not in ("reserve", "read"):
                await host.request(
                    action, {**body, "room_id": sample.other}, error="INVALID_ARGUMENT"
                )
            await host.request(action, {**body, "principal": "other"}, error="INVALID_ARGUMENT")
            value = await host.request(action, body, changed=changed)
            for key, record in [("input", spec["example"]), ("input", body), ("output", value)]:
                Draft202012Validator.check_schema(spec[key])
                Draft202012Validator(spec[key]).validate(record)
            return value

        token = await invoke("reserve", sample.scope)
        stream = await invoke("begin", {**token, "filename": "附件.txt"})
        assert await invoke("append", {**stream, "data": "YWJj"}) == {"size": 3}
        saved = await invoke("finish", stream)
        assert saved["attachment_id"] == token["upload_token"]
        assert await invoke("abort", stream, False) == {}
        part = await invoke(
            "read", {**sample.scope, "attachment_id": saved["attachment_id"]}, False
        )
        assert part == {**saved, "offset": 0, "data": "YWJj", "next_offset": None}
        assert not host.calls


async def test_lost_finish_and_shutdown_preserve_only_products(
    host: SubjectHarness, sample: Sample, monkeypatch: pytest.MonkeyPatch
) -> None:
    """提交后回包中断，重启按原室读成品，未完成的临时上传全部失效。"""
    from ghrah_subject.bootstrap import provider_host

    from .host import BROWSER

    streams = []
    original = temporary_uploads.TemporaryFile

    def opened(**kwargs):
        file = original(**kwargs)
        streams.append(file)
        return file

    monkeypatch.setattr(temporary_uploads, "TemporaryFile", opened)
    async with host.running():

        async def start():
            token = await host.request("room_attachment_reserve", sample.scope, changed=True)
            body = await host.request(
                "room_attachment_begin", {**token, "filename": "文件"}, changed=True
            )
            await host.request("room_attachment_append", {**body, "data": "YWJj"}, changed=True)
            return body

        product = await start()
        pending = await start()
        with monkeypatch.context() as patch:
            patch.setattr(provider_host, "encode", Mock(side_effect=ConnectionResetError))
            with pytest.raises(ConnectionResetError):
                await host.invoke(BROWSER, "room_attachment_finish", product)
        assert streams[0].closed and not streams[1].closed
        assert await host.request("room_attachment_abort", product) == {}
    assert all(stream.closed for stream in streams)
    async with host.running():
        for stream in (product, pending):
            await host.request("room_attachment_finish", stream, error="NOT_FOUND")
        await host.request(
            "room_attachment_read",
            {**sample.scope, "attachment_id": pending["upload_id"]},
            error="NOT_FOUND",
        )
        read = {**sample.scope, "attachment_id": product["upload_id"]}
        await host.request(
            "room_attachment_read", {**read, "room_id": sample.other}, error="NOT_FOUND"
        )
        for _ in range(2):
            assert (await host.request("room_attachment_read", read))["data"] == "YWJj"
        assert host.rows("SELECT attachment_id FROM room_attachments") == [(product["upload_id"],)]


@pytest.mark.parametrize("missing", ["append", "finish", "abort"])
async def test_browser_upload_needs_all_nested_permissions(
    host: SubjectHarness, sample: Sample, missing: str
) -> None:
    """缺少上传子动作时，浏览器整组拒绝，独立单室读许可继续可用。"""
    from ghrah_kernel.provider import ProviderFault

    from .host import BROWSER
    from .test_contract_samples import ATTACHMENTS, UPLOAD

    async with host.running(revoke=(UPLOAD[missing],)):
        names = set(ATTACHMENTS) | set(UPLOAD.values())
        assert names.isdisjoint(host.open(BROWSER, "/browser")["actions"])
        for action in names:
            with pytest.raises(ProviderFault) as rejected:
                await host.invoke(BROWSER, action, sample.scope)
            assert (rejected.value.code, rejected.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")
        path = f"/projects/{sample.project}/rooms/{sample.room}"
        assert "room_attachment_read" in host.open(BROWSER, path)["actions"]
        assert not host.rows("SELECT 1 FROM room_attachments")


async def test_model_reads_scoped_blocks_with_independent_token(
    host: SubjectHarness, sample: Sample
) -> None:
    """模型步骤只把自己的租约交给读取端口。原室按附件号和偏移逐块读取。"""
    from ghrah.legacy.chat.actor import Message
    from ghrah.legacy.chat.content import ContentBlock
    from ghrah_subject.agent_runtime.model_assets import model_content

    from .test_contract_samples import ALL

    async with host.running():
        token = await host.request("room_attachment_reserve", sample.scope, changed=True)
        upload = await host.request(
            "room_attachment_begin", {**token, "filename": "说明.txt"}, changed=True
        )
        content = ("文" * 11000).encode()
        for offset in range(0, len(content), CHUNK_BYTES):
            data = b64encode(content[offset : offset + CHUNK_BYTES]).decode()
            await host.request("room_attachment_append", {**upload, "data": data}, changed=True)
        metadata = await host.request("room_attachment_finish", upload, changed=True)
    async with host.running(chat=False, revoke=tuple(ALL - {"room_attachment_read"})):
        offsets = []

        async def read(lease: str, attachment_id: str, offset: int) -> dict:
            assert lease == "model-step" and attachment_id == metadata["attachment_id"]
            offsets.append(offset)
            return await host.request(
                "room_attachment_read",
                {"attachment_id": attachment_id, "offset": offset},
                path=f"/projects/{sample.project}/rooms/{sample.room}",
            )

        message = Message(
            "user",
            "",
            (ContentBlock("file", metadata["attachment_id"]),),
            (sample.project, sample.room),
        )
        blocks, size = await model_content(message, "model-step", read, len(content))
        assert offsets == [0, CHUNK_BYTES] and size == len(content)
        assert blocks == [{"type": "text", "text": f"附件 说明.txt\n{content.decode()}"}]
