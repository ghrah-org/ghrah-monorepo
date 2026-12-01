# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import json
import os
import socket
from dataclasses import asdict
from multiprocessing.connection import Connection
from pathlib import Path

import pytest

from ghrah_kernel.protocol import decode_envelope, encode_envelope
from ghrah_kernel.wire import MessageConnection

VECTORS = json.loads(
    Path(__file__).with_name("fixtures").joinpath("mechanism-e1-interop.json").read_text()
)


def fields(data):
    message = asdict(decode_envelope(data))
    if message["opaque_payload"] is not None:
        message["opaque_payload"] = message["opaque_payload"].hex()
    return message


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
