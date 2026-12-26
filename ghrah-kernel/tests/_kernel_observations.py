# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
# SPDX-License-Identifier: Apache-2.0

"""独立记录关停各项结果，避免首个断言掩盖其他差异。"""

import asyncio

from _mechanism.bootstrap import open_service_chain

from ghrah_kernel.client import RemoteError

REQUIRED = frozenset(
    "domains_live sessions_active handles objects invocations inflight event_records "
    "pending_subscriptions queued_events channels pipe_fds io_waiters event_waiters "
    "policy_requests supervision_waiters".split()
)


async def observe() -> dict:
    """在两个独立三服务实例上核查清理、参数顺序和管理句柄失效。"""
    row = {}
    async with open_service_chain() as host:
        client = host.control
        live = await client.stats()
        row["domains_live"] = live["domains_live"]
        row["missing_live"] = sorted(REQUIRED - live.keys())
        try:
            await client.shutdown(mode="now", domain_order=["x", "x"])
            row["duplicate_domain"] = "ACCEPTED"
        except RemoteError as exc:
            row["duplicate_domain"] = exc.code
    final = host.final_report["stats"]
    row["missing_final"] = sorted(REQUIRED - final.keys())
    row["nonzero_final"] = sorted(k for k in REQUIRED & final.keys() if final[k])
    async with open_service_chain() as host:
        client = host.control
        await client.close(client.session["proc_handle"])
        try:
            result = await client.shutdown(mode="now")
            row["shutdown_after_close"] = {"accepted": True, "clean": result.get("clean")}
        except RemoteError as exc:
            row["shutdown_after_close"] = {"accepted": False, "code": exc.code}
        await client.aclose()
        await asyncio.wait_for(host.process.wait(), 4)
    row["exit"] = host.process.returncode
    return row
