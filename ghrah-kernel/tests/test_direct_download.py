# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import sys
import time

import pytest
from _mechanism.bootstrap import open_service_chain
from test_events_streams import stream_command
from test_references import denied, probe
from test_service_chain import assert_clean

from ghrah_kernel.direct_download import TRANSPORT, receive_direct_download
from ghrah_kernel.wire import MAX_MESSAGE_BYTES

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="描述符交接依赖 Linux")


def test_cross_process_download_exceeds_e1_frame_and_revokes_delivered_endpoints():
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main")
            channel = await client.channel(source, direction="download", transport=TRANSPORT)
            reader = channel["handle_id"]
            offer = channel["data_offer"]
            assert channel["transport"] == TRANSPORT
            assert "data_offer" not in channel["delivery_receipt"]
            assert "effective_quota" not in channel
            await denied(client.read(reader), "NOT_SUPPORTED")
            loop = asyncio.get_running_loop()
            with await receive_direct_download(offer) as endpoint:
                with pytest.raises(OSError):
                    await receive_direct_download(offer)
                size = 4 * MAX_MESSAGE_BYTES
                transfer = asyncio.create_task(
                    stream_command(host, channel, "direct-write", size=size)
                )
                data = bytearray()
                async with asyncio.timeout(2):
                    while len(data) < size:
                        block = await loop.sock_recv(endpoint, min(65536, size - len(data)))
                        assert block
                        data.extend(block)
                assert await transfer == {"size": size}
                assert data == b"x" * size

                size = 64 * MAX_MESSAGE_BYTES
                blocked = asyncio.create_task(
                    stream_command(host, channel, "direct-write", size=size)
                )
                received = len(await asyncio.wait_for(loop.sock_recv(endpoint, 4096), 2))
                assert received and not blocked.done()
                await client.revoke({"type": "handle", "handle": source})
                async with asyncio.timeout(2):
                    while block := await loop.sock_recv(endpoint, 65536):
                        received += len(block)
                assert received < size
                assert await blocked == {"stopped": True}
                assert await stream_command(host, channel, "direct-write", size=1) == {
                    "stopped": True
                }
            await client.close(channel["handle_id"])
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
            with pytest.raises(OSError):
                await receive_direct_download(channel["data_offer"])
            assert await stream_command(host, channel, "direct-write", size=1) == {"stopped": True}
            await client.close(channel["handle_id"])
            await stream_command(host, channel, "close")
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
            with await receive_direct_download(channel["data_offer"]) as endpoint:
                assert await stream_command(host, channel, "direct-write", size=1) == {"size": 1}
                loop = asyncio.get_running_loop()
                async with asyncio.timeout(2):
                    assert await loop.sock_recv(endpoint, 1) == b"x"
                    assert await loop.sock_recv(endpoint, 1) == b""
                assert await stream_command(host, channel, "direct-write", size=1) == {
                    "stopped": True
                }
            await client.close(channel["handle_id"])
            await stream_command(host, channel, "close")
        assert_clean(host)

    asyncio.run(scenario())


def test_provider_exit_closes_direct_download():
    async def scenario():
        async with open_service_chain() as host:
            client = host.observer
            source = await client.open("/scheme/ability/main")
            channel = await client.channel(source, direction="download", transport=TRANSPORT)
            with await receive_direct_download(channel["data_offer"]) as endpoint:
                assert await stream_command(host, channel, "direct-write", size=1) == {"size": 1}
                loop = asyncio.get_running_loop()
                async with asyncio.timeout(2):
                    assert await loop.sock_recv(endpoint, 1) == b"x"
                    status = await host.control.kill(host.services["tools"]["domain_id"])
                    assert status["reaped"]
                    assert await loop.sock_recv(endpoint, 1) == b""
            await client.close(channel["handle_id"])
            assert (await client.stats())["channels"] == 0
        assert_clean(host)

    asyncio.run(scenario())
