# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按调用与目标域确认已派发的超时，不改变调用结算或服务重启策略。"""

from collections.abc import Mapping

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.process_reconciliation import supervision_snapshot

from .activation import Instance


async def _ack(client: KernelClient, request: dict, decision: str) -> None:
    # 回执超时时第一次提交可能已生效。内核允许按原调用、域和决定幂等重试。
    try:
        await client.ack_policy(request, decision)
        return
    except RemoteError as exc:
        if exc.code != "WAIT_TIMEOUT":
            raise
    except TimeoutError:
        pass
    await client.ack_policy(request, decision)


async def acknowledge_timeouts(
    client: KernelClient,
    requests: list[dict],
    domains: Mapping[str, dict],
    running: Mapping[str, Instance],
    desired: Mapping[str, str],
) -> None:
    """逐项核对当前实例。单次调用超时不终止服务，旧域的决定不能用于新域。"""
    for request in requests:
        domain_id = request["domain_id"]
        domain = domains.get(domain_id)
        decision = "stale"
        if domain and domain["state"] == "ready" and not domain["reaped"]:
            key = domain["service_key"]
            instance = running.get(key)
            # 动态 Agent 的意图另行持久化，退场时与普通服务一样先进入 stopping。
            if (
                instance is not None
                and instance.matches(domain)
                and instance.phase != "stopping"
                and desired.get(key) != "stopped"
            ):
                decision = "keep"
        await _ack(client, request, decision)


async def finish_timeouts(client: KernelClient) -> None:
    """监督已停止，服务回收期间新结算的超时也须按原域确认。"""
    snapshot = await supervision_snapshot(client)
    for request in snapshot["policy_requests"]:
        await _ack(client, request, "stale")
