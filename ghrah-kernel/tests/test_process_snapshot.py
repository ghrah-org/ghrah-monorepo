# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""监督快照必须在同一时刻核对全部域和待办，不能把交付失败当成空图。"""

from contextlib import asynccontextmanager
from multiprocessing import Pipe
from types import SimpleNamespace

import pytest

from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.kernel.calls import encode_wait
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel.tables import Domain
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.protocol import Envelope, decode_envelope, encode_envelope
from ghrah_kernel.wire import MAX_MESSAGE_BYTES, MessageConnection


@asynccontextmanager
async def connected(kernel, *, legacy=False, limit=MAX_MESSAGE_BYTES, role="bootstrap"):
    own, peer = Pipe()
    kernel.attach_caller(MessageConnection(peer, limit), "test", role, principal="init")
    client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own, limit))))
    try:
        if legacy:
            reply = await client._request("hello", credential="test", requires_ns_root=False)
            client.session = reply.meta
        else:
            await client.hello("test", requires_ns_root=False)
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
