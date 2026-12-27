# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""只拒绝可证明的同步互等，核对原调用记录及后续实际写入。"""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from _mechanism import bootstrap
from _mechanism.dependencies import AGENT, PATH
from _mechanism.liveness import barrier
from test_service_chain import assert_clean

from ghrah_kernel.payloads import encode_payload


@pytest.fixture
def root(tmp_path, monkeypatch):
    catalog = bootstrap.mechanism_catalog()
    records = tuple(
        replace(
            r,
            module="_mechanism.dependencies",
            arguments=(),
            configuration=json.dumps({"root": str(tmp_path), "kind": r.kind}),
        )
        if r.kind in ("ability", "agent") and r.variant == "normal"
        else r
        for r in catalog.records
    )
    monkeypatch.setattr(bootstrap, "mechanism_catalog", lambda: replace(catalog, records=records))
    return tmp_path


@asynccontextmanager
async def graph(**options):
    async with bootstrap.open_service_chain(**options) as host:
        c = host.observer
        h = await c.open(PATH)
        b = await c.open(AGENT)
        assert await c.call(b, "run", "prepare") == "ok"
        assert await c.call(h, "echo", "prepare") == "ok"
        await c.close(b)
        yield c, h
        await c.close(h)
        assert (await host.control.stats())["rpc_dependencies"]["active"] == 0
    assert_clean(host)
    assert not host.final_report["stats"]["rpc_dependencies"]["active"]


@pytest.mark.parametrize(
    "case", ["same", "alias", "cross", "after", "running", "independent", "queued", "detached"]
)
async def test_object_dependency(root, case):
    async with graph() as (c, h):
        result = await c.call(h, "echo", {"nested": case})
        stats = (await c.stats())["rpc_dependencies"]
        if case in ("same", "alias", "cross"):
            assert result == ["rejected", "WAIT_CYCLE", True]
            assert stats["rejected"] == 1
        elif case == "after":
            assert result[0].startswith("invocation:")
            assert result[1:] == ["CANCELLED", "NOT_DISPATCHED", "NOT_DISPATCHED", "WAIT_CYCLE"]
            assert stats["withdrawn"] == 1
        elif case == "running":
            assert result == "WAIT_CYCLE_ACTIVE" and stats["inflight_cycles"] == 1
        elif case == "independent":
            assert result == 1
        else:
            assert result == "submitted"
            if case == "queued":
                assert await c.call(h, "echo", "collect") == 1
            else:
                await barrier(root / "background")
        # 重走同一对象串行队列，禁止靠短暂睡眠断言没有迟到写入。
        expected = int(case in ("queued", "detached", "independent"))
        assert await c.call(h, "echo", "flush") == [expected, None]
        assert await c.call(h, "echo", {"nested": "independent"}) == expected + 1
        assert await c.call(h, "echo", "flush") == [expected + 1, None]


async def wait_edges(c, reason, count):
    async with asyncio.timeout(1.5):
        while (await c.stats())["rpc_dependencies"][reason] != count:
            await asyncio.sleep(0.002)


async def test_late_wait_breaks_only_queued_leaf(root):
    async with graph() as (c, h):
        running = await c.invoke(h, "echo", {"nested": "indirect"})
        await wait_edges(c, "object", 1)
        (root / "link").touch()
        r = await c.wait(running)
        assert r.settlement_state == "COMPLETED"
        assert r.value[1:] == ["CANCELLED", "NOT_DISPATCHED", "NOT_DISPATCHED", "WAIT_CYCLE"]
        await c.close(running)
        assert await c.call(h, "echo", "flush") == [0, None]
        assert (await c.stats())["rpc_dependencies"]["withdrawn"] == 1


async def test_wait_timeout_drops_only_dependency(root):
    async with graph() as (c, h):
        assert await c.call(h, "echo", "timeout") == "done"
        assert await c.call(h, "echo", "flush") == [1, None]


@pytest.mark.parametrize("n", [15, 16])
async def test_all_slot_holders_must_depend_on_callback(root, n):
    async with graph() as (c, h):
        handles = [await c.open(PATH) for _ in range(n)]
        refs = [
            await c.invoke(handle, "echo", "last" if i == 15 else "race")
            for i, handle in enumerate(handles)
        ]
        await asyncio.gather(*(barrier(root / ref) for ref in refs))
        (root / "go").touch()
        if n == 16:
            await wait_edges(c, "capacity", 15)
            (root / "last").touch()
        results = [await c.wait(ref, timeout_ms=3000) for ref in refs]
        assert all(r.error is None for r in results)
        assert sum(r.value == ["rejected", "WAIT_CYCLE", True] for r in results) == n - 15
        assert sorted(r.value for r in results if type(r.value) is int) == list(range(1, 16))
        assert (await c.stats())["rpc_dependencies"]["rejected"] == n - 15
        assert await c.call(h, "echo", "flush") == [15, None]
        for ref in refs + handles:
            await c.close(ref)


async def test_dependency_authority(root):
    async with graph() as (c, h):
        assert "rpc_dependency_v1" not in c.session
        fake = await c.rpc.exchange(
            dict(op="invoke", handle=h, action="echo", sync_parent="invocation:1"),
            encode_payload("write"),
        )
        assert fake.error.code == "ACCESS_DENIED"
        assert await c.call(h, "echo", "save") == "ok"
        assert await c.call(h, "echo", "stale") == "INVALID_DEPENDENCY"
        assert await c.call(h, "echo", "foreign") == "INVALID_DEPENDENCY"
        assert await c.call(h, "echo", {"nested": "independent", "sync_parent": "bogus"}) == 1
        assert await c.call(h, "echo", "flush") == [1, None]


@pytest.mark.parametrize("case", ["apply", "stale", "revoke", "expired"])
async def test_resume_after_event(root, case):
    async with graph() as (c, h):
        status, ticket, deadline = await c.call(
            h, "echo", "expired" if case == "expired" else "event"
        )
        assert status == "pending"
        assert await c.call(h, "echo", "probe") == [0, None]
        assert await c.call(h, "echo", ["resume", ticket]) == "WRONG_OWNER"
        if case == "stale":
            await c.call(h, "echo", "advance")
        if case == "expired":
            await asyncio.sleep(max(0, deadline - time.monotonic()))
        await c.call(h, "echo", "revoke" if case == "revoke" else "fire")
        await barrier(root / "resumed")
        outcome = dict(apply="applied", stale="STALE", revoke="REVOKED", expired="EXPIRED")
        if case == "apply":
            assert await c.call(h, "echo", "replay") == "DUPLICATE"
        assert await c.call(h, "echo", "probe") == [int(case == "apply"), outcome[case]]


async def test_mapped_dependency(root):
    env = {"GHRAH_SHARED_MAPPING": "1", "GHRAH_SHARED_MAPPING_LEGACY": "0"}
    async with graph(kernel_env=env) as (c, h):
        assert await c.call(h, "echo", {"nested": "large_alias"}) == [
            "rejected",
            "WAIT_CYCLE",
            True,
        ]
        assert await c.call(h, "echo", "flush") == [0, None]
        assert await c.call(h, "echo", {"nested": "large_independent"}) == 1
        assert await c.call(h, "echo", "flush") == [1, None]
        async with asyncio.timeout(1.5):
            while (stats := await c.stats())["mapping_reserved_bytes"]:
                await asyncio.sleep(0.002)
        assert stats["rpc_requests_created"] >= 1
        assert stats["rpc_requests"] == 0


async def test_duplicate_wait_keeps_first_dependency(root):
    async with graph() as (c, h):
        running = await c.invoke(h, "echo", "duplicate")
        await wait_edges(c, "active", 1)
        (root / "duplicate").touch()
        await barrier(root / "checked")
        assert (await c.stats())["rpc_dependencies"]["active"] == 1
        (root / "release").touch()
        assert (await c.wait(running)).value == "COMPLETED"
        await c.close(running)
