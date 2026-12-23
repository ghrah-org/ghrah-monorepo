# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import sys
import time

import pytest
from _mechanism.bootstrap import open_service_chain
from test_events_streams import stream_command
from test_references import basis, denied, probe, until
from test_service_chain import assert_clean

from ghrah_kernel.direct_download import TRANSPORT
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.protocol import Envelope, decode_envelope, encode_envelope
from ghrah_kernel.wire import MAX_MESSAGE_BYTES

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="描述符交接依赖 Linux")


def test_cross_process_download_exceeds_e1_frame_and_revokes_delivered_endpoints():
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main")
            channel = await client.channel(source, direction="download", transport=TRANSPORT)
            reader = channel["handle_id"]
            assert "data_offer" not in channel
            assert channel["transport"] == TRANSPORT
            assert "data_offer" not in channel["delivery_receipt"]
            assert "effective_quota" not in channel
            await denied(client.read(reader), "NOT_SUPPORTED")
            await denied(host.peer.receive_channel(channel), "INVALID_HANDLE")
            await denied(
                client.receive_channel({**channel, "channel_request_id": 0}), "INVALID_ARGUMENT"
            )
            async with await client.receive_channel(channel) as endpoint:
                await denied(client.receive_channel(channel), "CONFLICT")
                size = 4 * MAX_MESSAGE_BYTES
                transfer = asyncio.create_task(
                    stream_command(host, channel, "direct-write", size=size)
                )
                data = bytearray()
                async with asyncio.timeout(2):
                    while len(data) < size:
                        block = await endpoint.read(min(65536, size - len(data)))
                        assert block
                        data.extend(block)
                assert await transfer == {"size": size}
                assert data == b"x" * size

                size = 64 * MAX_MESSAGE_BYTES
                blocked = asyncio.create_task(
                    stream_command(host, channel, "direct-write", size=size)
                )
                received = len(await asyncio.wait_for(endpoint.read(4096), 2))
                assert received and not blocked.done()
                await client.revoke({"type": "handle", "handle": source})
                async with asyncio.timeout(2):
                    while block := await endpoint.read(65536):
                        received += len(block)
                assert received < size
                assert await blocked == {"stopped": True}
                assert await stream_command(host, channel, "direct-write", size=1) == {
                    "stopped": True
                }
            await stream_command(host, channel, "close")
            stats = await client.stats()
            assert stats["channels"] == stats["pipe_fds"] == stats["io_waiters"] == 0
        assert_clean(host)

    asyncio.run(scenario())


def test_direct_download_cannot_be_collected_after_revocation():
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main")
            channel = await client.channel(source, direction="download", transport=TRANSPORT)
            await client.revoke({"type": "handle", "handle": source})
            await denied(client.receive_channel(channel), "INVALID_HANDLE")
            assert (await client.stats())["channels"] == 0
        assert_clean(host)

    asyncio.run(scenario())


def test_direct_download_requires_provider_opt_in_without_leaking_provider_object():
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main/legacy-channel")
            before = await probe(host)
            await denied(
                client.channel(source, direction="download", transport=TRANSPORT),
                "NOT_SUPPORTED",
            )
            after = await probe(host)
            assert after["opened"] == before["opened"] + 1
            assert after["closed"] == before["closed"] + 1
            assert (await client.stats())["channels"] == 0

            channel = await client.channel(source, direction="download")
            assert channel["effective_quota"] == 4096
            await client.close(channel["handle_id"])
            await stream_command(host, channel, "close")
        assert_clean(host)

    asyncio.run(scenario())


def test_direct_download_expiry_closes_an_installed_reader():
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main")
            short = (await client.dup(source, expiry=time.monotonic() + 0.8))["handle_id"]
            channel = await client.channel(short, direction="download", transport=TRANSPORT)
            async with await client.receive_channel(channel) as endpoint:
                assert await stream_command(host, channel, "direct-write", size=1) == {"size": 1}
                async with asyncio.timeout(2):
                    assert await endpoint.read(1) == b"x"
                    assert await endpoint.read(1) == b""
                assert await stream_command(host, channel, "direct-write", size=1) == {
                    "stopped": True
                }
            await stream_command(host, channel, "close")
        assert_clean(host)

    asyncio.run(scenario())


def test_provider_exit_closes_direct_download():
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main")
            channel = await client.channel(source, direction="download", transport=TRANSPORT)
            async with await client.receive_channel(channel) as endpoint:
                assert await stream_command(host, channel, "direct-write", size=1) == {"size": 1}
                async with asyncio.timeout(2):
                    assert await endpoint.read(1) == b"x"
                    status = await host.control.kill(host.services["tools"]["domain_id"])
                    assert status["reaped"]
                    assert await endpoint.read(1) == b""
            assert (await client.stats())["channels"] == 0
        assert_clean(host)

    asyncio.run(scenario())


@pytest.mark.parametrize("lost", ["provider", "caller"])
def test_partial_handoff_reclaims_both_ends_when_other_session_disconnects(lost):
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main")
            channel = await client.channel(source, direction="download", transport=TRANSPORT)
            writer = channel["delivery_receipt"]["handle_id"]
            if lost == "provider":
                async with await client.receive_channel(channel) as endpoint:
                    assert await stream_command(host, channel, "disconnect") == {
                        "disconnected": True,
                    }
                    assert await asyncio.wait_for(endpoint.read(1), 2) == b""
                    await denied(client.close(channel["handle_id"]), "INVALID_HANDLE")
            else:
                assert await stream_command(host, channel, "direct-claim") == {"claimed": True}
                await client.aclose()

            async def reclaimed():
                return (await host.control.stats())["channels"] == 0

            await until(reclaimed)
            if lost == "caller":
                assert await stream_command(host, channel, "direct-write", size=1) == {
                    "stopped": True
                }
                assert "data_offer" not in channel["delivery_receipt"]
                await stream_command(host, channel, "close")
            assert writer != channel["handle_id"]
        assert_clean(host)

    asyncio.run(scenario())


@pytest.mark.parametrize("ipc", ["nonblocking", "threaded"])
def test_revocation_while_channel_reply_waits_behind_real_e1_frames(ipc):
    async def scenario():
        async with open_service_chain(raw_peer_ipc=ipc) as host:
            endpoint = host.peer.rpc.endpoint
            sequence = 0

            async def send(op, payload=None, **meta):
                nonlocal sequence
                sequence += 1
                await endpoint.send(
                    encode_envelope(Envelope("request", sequence, {"op": op, **meta}, payload))
                )
                return sequence

            async def receive():
                return decode_envelope(await asyncio.wait_for(endpoint.receive(), 2))

            await send("hello", credential=host.peer_token)
            greeting = (await receive()).meta
            await send("open", base=greeting["ns_root_handle"], path="/scheme/ability/main")
            source = (await receive()).meta["handle_id"]
            await send("invoke", encode_payload("x" * 48000), handle=source, action="echo")
            invocation = (await receive()).meta["invocation_id"]
            await send("wait", invocation=invocation, timeout_ms=1000)
            assert len((await receive()).opaque_payload) >= 48000

            for _ in range(11):
                await send("wait", invocation=invocation, timeout_ms=1000)
            request_id = await send(
                "channel", handle=source, direction="download", transport=TRANSPORT
            )

            async def installed():
                return (await host.control.stats())["channels"] == 1

            await until(installed)
            await host.control.revoke(basis(host))
            responses = {reply.req_id: reply for reply in [await receive() for _ in range(12)]}
            queued = responses[request_id]
            assert queued.error.code == "CHANNEL_REVOKED"
            assert not queued.meta
            assert (await host.control.stats())["channels"] == 0
        assert_clean(host)

    asyncio.run(scenario())
