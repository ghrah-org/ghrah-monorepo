# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""监督快照必须在同一时刻核对全部域和待办，不能把交付失败当成空图。"""

import asyncio
from contextlib import asynccontextmanager
from multiprocessing import Pipe
from types import SimpleNamespace

import pytest

from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.kernel import snapshots
from ghrah_kernel.kernel.calls import encode_wait
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel.tables import Domain
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.protocol import Envelope, ErrorRecord, decode_envelope, encode_envelope
from ghrah_kernel.snapshot_contract import SNAPSHOT_PAGES, page
from ghrah_kernel.wire import MAX_MESSAGE_BYTES, MessageConnection


@asynccontextmanager
async def connected(
    kernel,
    *,
    legacy=False,
    limit=MAX_MESSAGE_BYTES,
    role="bootstrap",
    frames=None,
    paging=True,
    exit_ack=False,
    diagnostics=False,
):
    own, peer = Pipe()

    class RecordingConnection(MessageConnection):
        def send(self, data):
            if frames is not None:
                frames.append(data)
            super().send(data)

    kernel.attach_caller(
        RecordingConnection(peer, limit), "test", role, principal="init", diagnostics=diagnostics
    )
    client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own, limit))))
    try:
        if legacy:
            reply = await client._request("hello", credential="test", requires_ns_root=False)
            client.session = reply.meta
        else:
            await client.hello(
                "test",
                requires_ns_root=False,
                accept_snapshot_pages=paging,
                accept_exit_ack=exit_ack,
            )
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def kernel():
    instance = Kernel()
    try:
        yield instance
    finally:
        await instance.aclose()
        assert not instance.errors


def populate(kernel, count, *, name="worker", pending=1):
    for index in range(count):
        ref = f"domain:{index}"
        kernel.processes.domains[ref] = Domain(
            ref,
            name,
            "worker",
            SimpleNamespace(pid=10000 + index),
            None,
            state="stopped",
            exit_code=0,
            reaped=True,
            expected_stop=True,
            spawn_key=f"{index:032x}",
            entry_key="worker",
            schemes={"worker": f"scheme:{index}"},
        )
    for index in range(pending):
        key = f"pending:{index}"
        kernel.policy_requests[key] = {
            "invocation_id": key,
            "domain_id": f"domain:{index}",
            "status": "pending",
        }
    kernel.policy_requests["reserved"] = {"status": "reserved"}
    kernel.fact_revision = 7


def expected(kernel):
    return {
        "domains": [kernel.processes.status(key) for key in kernel.processes.domains],
        "policy_requests": [
            item.copy() for item in kernel.policy_requests.values() if item["status"] == "pending"
        ],
        "revision": kernel.fact_revision,
    }


@pytest.mark.parametrize(("count", "pending"), [(0, 0), (0, 2), (3, 1)])
async def test_legacy_snapshot_matches_all_facts(kernel, count, pending):
    populate(kernel, count, pending=pending)
    async with connected(kernel, legacy=True) as client:
        assert await client.process_snapshot() == expected(kernel)


@pytest.mark.parametrize(("count", "name"), [(500, "worker"), (1, "测试" * 12000)])
async def test_legacy_oversize_keeps_settlement_but_never_delivers_a_prefix(kernel, count, name):
    populate(kernel, count, name=name)
    assert len(encode_payload(expected(kernel))) > MAX_MESSAGE_BYTES
    async with connected(kernel, legacy=True) as client:
        with pytest.raises(RemoteError) as caught:
            await client.process_snapshot()
        result = caught.value.receipt
        assert caught.value.code == result.delivery_status == "MESSAGE_TOO_LARGE"
        assert result.settlement_state == "COMPLETED" and result.value is None
        assert result.effect_evidence == "PROVIDER_REPORTED_NO_EFFECT"


def test_wait_boundary_includes_the_final_envelope():
    reply = Envelope(
        "response",
        65536,
        {"delivery_status": "DELIVERED", "call_error": None, "settlement_state": "COMPLETED"},
        encode_payload({"domains": [], "policy_requests": [], "revision": 1}),
    )
    size = len(encode_envelope(reply))
    assert decode_envelope(encode_wait(reply, size)) == reply
    compact = decode_envelope(encode_wait(reply, size - 1))
    assert compact.meta["delivery_status"] == "MESSAGE_TOO_LARGE"
    assert compact.meta["settlement_state"] == "COMPLETED"
    assert compact.opaque_payload is None


@pytest.mark.parametrize(("count", "name"), [(500, "worker"), (1, "测试" * 12000)])
async def test_large_snapshot_reassembles_exact_frozen_facts(kernel, count, name):
    populate(kernel, count, name=name, pending=64)
    facts = expected(kernel)
    assert len(encode_payload(facts)) > MAX_MESSAGE_BYTES
    async with connected(kernel) as client:
        assert await client.process_snapshot() == facts


def view_id(client, n=1):
    return f"{client.session['session_id']}:{n:032x}"


async def fetch(client, **params):
    return await client.call(client.session["proc_handle"], "snapshot", params)


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("old_kernel", [True, False])
async def test_compatibility_requires_both_ends(kernel, legacy, old_kernel, monkeypatch):
    if old_kernel:
        # 旧内核忽略不认识的 hello 偏好，不在回执中选中扩展。
        create = kernel._new_session

        def old_session(*args, **kwargs):
            kwargs.pop("snapshot_pages")
            return create(*args, **kwargs)

        monkeypatch.setattr(kernel, "_new_session", old_session)
    async with connected(kernel, legacy=legacy) as client:
        selected = not legacy and not old_kernel
        assert (client.session.get(SNAPSHOT_PAGES) is True) is selected
        populate(kernel, 2)
        assert await client.process_snapshot() == await fetch(client) == expected(kernel)
        populate(kernel, 300)
        with pytest.raises(RemoteError) as error:
            await fetch(client)
        assert error.value.code == "MESSAGE_TOO_LARGE"
        if selected:
            assert await client.process_snapshot() == expected(kernel)
        else:
            with pytest.raises(RemoteError) as error:
                await client.process_snapshot()
            assert error.value.code == "MESSAGE_TOO_LARGE"
            with pytest.raises(RemoteError) as error:
                await fetch(client, view=view_id(client), offset=0)
            assert error.value.code == "NOT_SUPPORTED"
        assert kernel.stats()["snapshot_views"] == 0


async def test_only_bootstrap_negotiates_snapshot_pages(kernel):
    async with connected(kernel, role="observer") as client:
        assert SNAPSHOT_PAGES not in client.session
        assert "proc_handle" not in client.session


async def test_new_client_can_disable_paging(kernel):
    async with connected(kernel, paging=False) as client:
        assert SNAPSHOT_PAGES not in client.session
        assert await client.process_snapshot() == expected(kernel)


async def test_full_frames_include_wait_metadata_and_page_headers(kernel):
    populate(kernel, 12, name="换代🚀" * 25)
    frames = []
    async with connected(kernel, limit=1536, frames=frames) as client:
        client.rpc._next_id = 2**32
        assert await client.process_snapshot() == expected(kernel)
        assert max(map(len, frames)) <= 1536
        replies = [decode_envelope(frame) for frame in frames]
        assert sum(reply.meta.get("delivery_status") == "DELIVERED" for reply in replies) > 3
        assert kernel.stats()["snapshot_views"] == 0


async def test_interleaved_views_freeze_late_exit_policy_and_revision(kernel, monkeypatch):
    populate(kernel, 12)
    before = expected(kernel)
    async with connected(kernel, limit=2048) as client:
        first_ready, resume = asyncio.Event(), asyncio.Event()
        call = client.call
        views = set()

        async def interleave(handle, action, arguments):
            part = await call(handle, action, arguments)
            if arguments.get("offset") == 0:
                views.add(part["view"])
                assert not part["done"]
                if len(views) == 1:
                    first_ready.set()
                    await resume.wait()
                else:
                    assert kernel.stats()["snapshot_views"] == 2
            return part

        monkeypatch.setattr(client, "call", interleave)
        async with asyncio.timeout(5):
            first = asyncio.create_task(client.process_snapshot())
            await first_ready.wait()
            kernel.processes.domains["domain:11"].schemes.clear()
            kernel.processes.domains["domain:11"].exit_code = 17
            kernel.policy_requests["pending:0"]["status"] = "acked"
            kernel.notify_supervision({"type": "process_exited"})
            after = expected(kernel)
            assert await client.process_snapshot() == after
            assert kernel.stats()["snapshot_views"] == 1
            resume.set()
            assert await first == before
        assert len(views) == 2
        assert kernel.stats()["snapshot_views"] == 0


async def test_view_quota_replay_exact_offsets_and_ownership(kernel):
    populate(kernel, 20)
    async with connected(kernel, limit=2048) as client, connected(kernel) as peer:
        view = view_id(client)
        start = await fetch(client, view=view, offset=0)
        assert not start["done"]
        kernel.fact_revision += 1
        assert await fetch(client, view=view, offset=0) == start
        with pytest.raises(RemoteError) as error:
            await fetch(peer, release=view)
        assert error.value.code == "ACCESS_DENIED"
        with pytest.raises(RemoteError) as error:
            await fetch(peer, view=view, offset=0)
        assert error.value.code == "ACCESS_DENIED"
        for offset in (-1, True, 1, start["total"]):
            with pytest.raises(RemoteError) as error:
                await fetch(client, view=view, offset=offset)
            assert error.value.code == "INVALID_ARGUMENT"
        for n in range(2, snapshots.MAX_VIEWS + 1):
            await fetch(client, view=view_id(client, n), offset=0)
        assert kernel.stats()["snapshot_views"] == snapshots.MAX_VIEWS
        with pytest.raises(RemoteError) as error:
            await client.process_snapshot()
        assert error.value.code == "QUOTA_EXCEEDED"
        assert await fetch(client, release=view) == await fetch(client, release=view) == {}
        assert await client.process_snapshot() == expected(kernel)
    await asyncio.gather(*(task for _, task in kernel._connections))
    assert kernel.stats()["snapshot_views"] == 0


async def test_byte_quota_and_shutdown_release(kernel, monkeypatch):
    populate(kernel, 3)
    async with connected(kernel) as client:
        monkeypatch.setattr(snapshots, "MAX_SNAPSHOT_BYTES", len(encode_payload(expected(kernel))))
        await fetch(client, view=view_id(client), offset=0)
        with pytest.raises(RemoteError) as error:
            await client.process_snapshot()
        assert error.value.code == "QUOTA_EXCEEDED"
        assert kernel.stats()["snapshot_views"] == 1
        reply = await client.shutdown()
        assert reply["clean"] and reply["stats"]["snapshot_views"] == 0


async def test_cancel_during_read_releases_view(kernel, monkeypatch):
    populate(kernel, 12)
    async with connected(kernel, limit=2048) as client:
        call = client.call
        started = asyncio.Event()

        async def pause(handle, action, arguments):
            if arguments.get("offset", 0) > 0:
                started.set()
                await asyncio.Event().wait()
            return await call(handle, action, arguments)

        monkeypatch.setattr(client, "call", pause)
        async with asyncio.timeout(3):
            job = asyncio.create_task(client.process_snapshot())
            await started.wait()
            assert kernel.stats()["snapshot_views"] == 1
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        assert kernel.stats()["snapshot_views"] == 0


@pytest.mark.parametrize("expire_again", [True, False])
async def test_expiry_discards_prefix_and_retries_only_once(kernel, monkeypatch, expire_again):
    populate(kernel, 16)
    async with connected(kernel, limit=2048) as client:
        call = client.call
        views = set()
        monkeypatch.setattr(snapshots, "VIEW_SECONDS", 0)

        async def expire(handle, action, arguments):
            result = await call(handle, action, arguments)
            if arguments.get("offset") == 0:
                views.add(result["view"])
                if len(views) == 1:
                    assert kernel.stats()["snapshot_views"] == 0
                    kernel.processes.domains["domain:0"].exit_code = 5
                    if not expire_again:
                        monkeypatch.setattr(snapshots, "VIEW_SECONDS", 10)
            return result

        monkeypatch.setattr(client, "call", expire)
        if expire_again:
            with pytest.raises(RemoteError) as error:
                await client.process_snapshot()
            assert error.value.code == "SNAPSHOT_EXPIRED"
        else:
            assert await client.process_snapshot() == expected(kernel)
        assert len(views) == 2
        assert kernel.stats()["snapshot_views"] == 0


async def test_wait_timeout_replays_the_same_page(kernel, monkeypatch):
    populate(kernel, 15)
    facts = expected(kernel)
    async with connected(kernel, limit=2048) as client:
        call = client.call
        lost = []

        async def drop(handle, action, arguments):
            part = await call(handle, action, arguments)
            if arguments.get("offset") and len(lost) < 2:
                lost.append(part)
                if len(lost) == 1:
                    kernel.fact_revision += 1
                    raise RemoteError(ErrorRecord("WAIT_TIMEOUT", "模拟回执丢失"))
            return part

        monkeypatch.setattr(client, "call", drop)
        assert await client.process_snapshot() == facts
        assert len(lost) == 2 and lost[0] == lost[1]
        assert kernel.stats()["snapshot_views"] == 0


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "gap",
        "view",
        "total",
        "no_progress",
        "encoding",
        "premature_end",
        "no_end",
        "domains",
        "policy_requests",
    ],
)
async def test_partial_or_conflicting_response_never_returned(kernel, monkeypatch, fault):
    populate(kernel, 2, pending=2)
    facts = expected(kernel)
    if fault in ("domains", "policy_requests"):
        facts[fault].append(facts[fault][0])
    data = encode_payload(facts)
    client = KernelClient(None)
    client.session = {"session_id": "session:1", "proc_handle": "proc", SNAPSHOT_PAGES: True}
    released = []

    async def corrupt(handle, action, arguments):
        if "release" in arguments:
            released.append(arguments["release"])
            return {}
        view, offset = arguments["view"], arguments["offset"]
        part = page(view, data, offset, 250)
        if offset == 250:
            if fault == "duplicate":
                return page(view, data, 0, 250)
            if fault == "gap":
                part["offset"] += 1
            if fault == "view":
                part["view"] += "x"
            if fault == "total":
                part["total"] += 1
            if fault == "no_progress":
                part["data"] = ""
            if fault == "encoding":
                part["data"] = "%%%"
            if fault == "premature_end":
                part["done"] = True
        if fault == "no_end":
            part["done"] = False
        return part

    monkeypatch.setattr(client, "call", corrupt)
    with pytest.raises(RemoteError) as error:
        await client.process_snapshot()
    assert error.value.code == "PROTOCOL_ERROR"
    assert len(released) == 1
