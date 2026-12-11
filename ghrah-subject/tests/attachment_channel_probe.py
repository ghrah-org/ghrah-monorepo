"""子进程测试探针。只记录通道生命周期，并可暂停 Subject 的第二次写入。"""

import asyncio
import json
import os
import sys
from pathlib import Path

from ghrah_kernel.channel_endpoint import DataEndpoint
from ghrah_kernel.direct_download import TRANSPORT
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel.streams import Streams

_TRACE = Path(os.environ["ROOM_CHANNEL_TRACE"])
_GATE = os.environ.get("ROOM_CHANNEL_PAUSE") == "1"
_ROLES = {
    "ghrah_subject.__main__": "subject",
    "ghrah_core.project_runtime.core_management": "core",
    "ghrah_subject.agent_runtime.project_worker": "worker",
}
_initialize = DataEndpoint.__init__
_write = DataEndpoint.write
_close = DataEndpoint._close
_create = Streams.create
_forget = Streams._forget_direct
_release = Kernel._release
_close_reference = Kernel._close
_sources: set[str] = set()


def _record(event, **facts):
    with _TRACE.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"event": event, "pid": os.getpid(), **facts}) + "\n")


def _role():
    spec = getattr(sys.modules["__main__"], "__spec__", None)
    return _ROLES.get(spec.name) if spec else None


def _endpoint(self, caller, reference, socket_):
    _initialize(self, caller, reference, socket_)
    if role := _role():
        _record("endpoint", role=role, reference=reference)


async def _write_endpoint(self, data):
    role = _role()
    if _GATE and role == "subject" and getattr(self, "_test_first_chunk_written", False):
        _record("gated", role=role, reference=self._reference)
        await asyncio.Future()
    await _write(self, data)
    if role:
        self._test_first_chunk_written = True
        _record("wrote", role=role, reference=self._reference, size=len(data))


async def _close_endpoint(self):
    await _close(self)
    if role := _role():
        _record("fd_closed", role=role, reference=self._reference, closed=self._socket.fileno() < 0)


async def _new_stream(self, session, meta, request_id=None):
    result = await _create(self, session, meta, request_id)
    if meta.get("transport") == TRANSPORT:
        _sources.add(meta["handle"])
        _record(
            "channel",
            action=meta["action"],
            channel=result["channel_id"],
            reader=result["handle_id"],
            writer=result["delivery_receipt"]["handle_id"],
            source=meta["handle"],
        )
    return result


def _forget_stream(self, stream):
    _forget(self, stream)
    references = (stream.reader, stream.writer)
    _record(
        "channel_closed",
        channel=stream.object_id,
        closed=(
            stream.direct._reader.fileno() < 0
            and stream.direct._writer.fileno() < 0
            and stream.direct._listener is None
            and all(
                not (set(references) & session.handles.keys())
                for session in self.kernel.sessions.values()
            )
            and stream.object_id not in self.records
        ),
    )


async def _release_object(self, obj):
    was_present = obj.kind == "channel" and obj.object_id in self.objects
    await _release(self, obj)
    if was_present and obj.object_id not in self.objects:
        _record("object_released", channel=obj.object_id)


async def _close_source(self, session, reference):
    result = await _close_reference(self, session, reference)
    if reference in _sources and reference not in session.handles:
        _sources.remove(reference)
        _record("source_closed", reference=reference)
    return result


DataEndpoint.__init__ = _endpoint
DataEndpoint.write = _write_endpoint
DataEndpoint._close = _close_endpoint
Streams.create = _new_stream
Streams._forget_direct = _forget_stream
Kernel._release = _release_object
Kernel._close = _close_source
