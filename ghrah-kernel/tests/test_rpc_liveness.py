# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""同一受管图覆盖普通名额、取消和跨服务回调。"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from _mechanism import bootstrap
from _mechanism.liveness import barrier
from test_service_chain import assert_clean

from ghrah_kernel.client import RemoteError


@pytest.fixture
def service_root(tmp_path, monkeypatch):
    catalog = bootstrap.mechanism_catalog()
    records = tuple(
        replace(
            r,
            module="_mechanism.liveness",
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
async def occupied(root, n, *, mode="hold", deadline=False, ignore=False):
    async with bootstrap.open_service_chain() as host:
        c = host.observer
        handles = [await c.open("/scheme/ability/main", actions=["echo"]) for _ in range(n + 1)]
        if mode != "hold":
            agent = await c.open("/scheme/agent/demo", actions=["run"])
            assert await c.call(agent, "run", "prepare") == "ready"
            await c.close(agent)
        refs = []
        try:
            for i in range(n):
                refs.append(
                    await c.invoke(
                        handles[i],
                        "echo",
                        {"index": i, "mode": mode, "ignore": ignore and i == n - 1},
                        timeout_ms=500 if deadline and i == n - 1 else None,
                    )
                )
            await asyncio.gather(*(barrier(root / f"entered-{i}") for i in range(n)))
            yield c, handles, refs
        finally:
            (root / "release").touch()
        for i, ref in enumerate(refs):
            await barrier(root / f"exited-{i}")
            await c.close(ref)
            assert await c.call(handles[i], "echo", str(i)) == str(i)
        for handle in handles:
            await c.close(handle)
    assert_clean(host)


async def stopped(c, ref, state="CANCELLED"):
    result = await c.wait(ref, timeout_ms=3000)
    assert (result.settlement_state, result.dispatch_fact, result.effect_evidence) == (
        state,
        "DISPATCHED",
        "UNKNOWN",
    )


@pytest.mark.parametrize(
    "case", ["partial", "full", "batch", "expiry15", "expiry", "uncooperative"]
)
async def test_cancel_capacity_and_object_reuse(service_root, case):
    root = service_root
    n = 15 if case in ("partial", "expiry15") else 16
    async with occupied(
        root, n, deadline=case.startswith("expiry"), ignore=case == "uncooperative"
    ) as (
        c,
        handles,
        refs,
    ):
        if case == "full":
            extra = await c.invoke(handles[-1], "echo", "overflow")
            with pytest.raises(RemoteError) as error:
                await c.wait(extra, timeout_ms=50)
            assert error.value.code == "WAIT_TIMEOUT"
            assert (await c.cancel(extra))["accepted"]
            result = await c.wait(extra)
            assert result.dispatch_fact == result.effect_evidence == "NOT_DISPATCHED"
            assert result.settlement_state == "CANCELLED"
            await c.close(extra)
        targets = range(n) if case == "batch" else [n - 1]
        if not case.startswith("expiry"):
            for i in targets:
                assert (await c.cancel(refs[i]))["accepted"]
        for i in targets:
            await stopped(c, refs[i], "TIMED_OUT" if case.startswith("expiry") else "CANCELLED")
            await barrier(root / f"interrupted-{i}")
        reuse = await c.invoke(handles[n - 1], "echo", "reuse")
        if case == "uncooperative":
            with pytest.raises(RemoteError) as error:
                await c.wait(reuse, timeout_ms=50)
            assert error.value.code == "WAIT_TIMEOUT"
            assert not (root / f"exited-{n - 1}").exists()
            (root / "release").touch()
        assert (await c.wait(reuse)).value == "reuse"
        await c.close(reuse)
        if case not in ("uncooperative", "batch"):
            assert not (root / "exited-0").exists()
    assert not (root / "overflow").exists()


@pytest.mark.parametrize("case", ["sync15", "sync16", "defer16"])
async def test_independent_callback_progress(service_root, case):
    root = service_root
    n = 15 if case == "sync15" else 16
    mode = "defer" if case == "defer16" else "sync"
    async with occupied(root, n, mode=mode) as (c, _, refs):
        (root / "start").touch()
        await barrier(root / "submitted")
        if case == "sync16":
            assert not (root / "leaf").exists()
            assert (await c.cancel(refs[-1]))["accepted"]
            await stopped(c, refs[-1])
            await barrier(root / f"interrupted-{n - 1}")
        for i, ref in enumerate(refs):
            if case == "sync16" and i == n - 1:
                continue
            result = await c.wait(ref)
            assert result.value == ("pending" if mode == "defer" and i == 0 else "ok")
        assert (root / "leaf").exists()
