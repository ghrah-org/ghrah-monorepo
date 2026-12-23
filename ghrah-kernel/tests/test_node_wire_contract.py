# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import os
import socket
import sys
from dataclasses import asdict
from multiprocessing.connection import Connection
from pathlib import Path

import pytest

from ghrah_kernel.endpoint import AsyncEndpoint, NonblockingEndpoint
from ghrah_kernel.payloads import decode_payload, encode_payload
from ghrah_kernel.process_reconciliation import EXIT_ACK
from ghrah_kernel.protocol import decode_envelope, encode_envelope
from ghrah_kernel.snapshot_contract import SNAPSHOT_PAGES, page
from ghrah_kernel.wire import MessageConnection

PRODUCT = Path(__file__).resolve().parents[2]
VECTORS = {
    **json.loads(
        Path(__file__).with_name("fixtures").joinpath("mechanism-e1-interop.json").read_text()
    ),
    **json.loads((PRODUCT / "contracts/kernel/shared-mapping/v1/e1-vectors.json").read_text()),
    **json.loads((PRODUCT / "contracts/kernel/rpc-payload/v1/e1-vectors.json").read_text()),
}


def fields(data):
    message = asdict(decode_envelope(data))
    if message["opaque_payload"] is not None:
        message["opaque_payload"] = message["opaque_payload"].hex()
    return message


def test_exit_ack_vectors_match_the_negotiated_builtin_contract():
    def message(name):
        return decode_envelope(bytes.fromhex(VECTORS[name]["frame"])[4:])

    assert message("exit ack hello").meta[EXIT_ACK] is True
    request = message("exit ack invoke")
    assert request.meta["op"] == "invoke" and request.meta["action"] == "ack_exit"
    fields = decode_payload(request.opaque_payload)
    assert fields.keys() == {"domain_id", "service_key", "spawn_key"}
    reply = message("exit ack wait")
    assert reply.meta["effect_evidence"] == "PROVIDER_REPORTED_EFFECT"
    assert decode_payload(reply.opaque_payload) == {**fields, "confirmed": True}


def test_snapshot_vectors_match_the_negotiated_builtin_contract():
    def message(name):
        return decode_envelope(bytes.fromhex(VECTORS[name]["frame"])[4:])

    assert message("snapshot hello").meta[SNAPSHOT_PAGES] is True
    request = message("snapshot invoke")
    assert request.meta["op"] == "invoke" and request.meta["action"] == "snapshot"
    arguments = decode_payload(request.opaque_payload)
    assert arguments["offset"] == 0
    facts = encode_payload({"domains": [], "policy_requests": [], "revision": 7})
    reply = message("snapshot wait")
    assert reply.meta["delivery_status"] == "DELIVERED"
    assert decode_payload(reply.opaque_payload) == page(arguments["view"], facts, 0, len(facts))


@pytest.mark.parametrize("name", VECTORS)
def test_shared_e1_frame(name):
    vector = VECTORS[name]
    frame = bytes.fromhex(vector["frame"])
    raw, peer = socket.socketpair()
    with raw, peer, Connection(os.dup(peer.fileno())) as connection, raw.makefile("rb") as reader:
        endpoint = MessageConnection(connection)
        raw.sendall(frame)
        data = endpoint.receive()
        assert fields(data) == vector["envelope"]

        endpoint.send(encode_envelope(decode_envelope(data)))
        length = int.from_bytes(reader.read(4), "big")
        assert length == len(data)
        assert fields(reader.read(length)) == vector["envelope"]


@pytest.mark.skipif(sys.platform != "linux", reason="验证 Linux Unix 流端点")
@pytest.mark.parametrize("name", VECTORS)
async def test_nonblocking_endpoint_shares_e1_frame_with_threaded_peer(name):
    vector = VECTORS[name]
    raw, peer = socket.socketpair()
    with raw, peer, Connection(peer.detach()) as connection:
        async with asyncio.timeout(5):
            endpoint = NonblockingEndpoint(MessageConnection(connection))
            raw.setblocking(False)
            try:
                await asyncio.get_running_loop().sock_sendall(raw, bytes.fromhex(vector["frame"]))
                data = await endpoint.receive()
                assert fields(data) == vector["envelope"]
                raw.setblocking(True)
                reader = AsyncEndpoint(MessageConnection(Connection(raw.detach())))
                try:
                    await endpoint.send(encode_envelope(decode_envelope(data)))
                    assert fields(await reader.receive()) == vector["envelope"]
                finally:
                    await reader.aclose()
            finally:
                await endpoint.aclose()
