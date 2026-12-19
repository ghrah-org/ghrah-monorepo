# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""通用监督者核对启动失败与迟到的创建结果。"""

from typing import TYPE_CHECKING

from .process_reconciliation import Launch, not_created, supervision_snapshot

if TYPE_CHECKING:
    from .supervisor import ServiceState, Supervisor


async def resolve_launch(supervisor: Supervisor, state: ServiceState, snapshot: dict) -> bool:
    """原启动已失败，迟到的匹配域只回收，不再登记为新代次。"""
    launch = state.unconfirmed
    if launch is None:
        return True
    domain = launch.find(snapshot, state.kernel["domain_id"] if state.kernel else None)
    if not domain:
        state.phase = "Failed"
        return False
    state.kernel = domain
    if domain["schemes"] and domain["state"] == "ready" and state.registration is None:
        state.registration = await supervisor.client.register(
            domain["domain_id"], supervisor.schemes[state.spec.kind], "initial"
        )
    await supervisor._kill_current(state)
    state.unconfirmed = None
    return True


async def failed_launch(
    supervisor: Supervisor, state: ServiceState, launch: Launch, error: BaseException
) -> None:
    """保留原失败原因，只有确认没有遗留域后才允许按策略重试。"""
    state.error = f"{getattr(error, 'code', type(error).__name__)}: {error}"
    state.phase = "Failed"
    supervisor.record(state, "start_failed", error=state.error)
    if state.unconfirmed is not None:
        if state.kernel is None and not_created(error):
            state.unconfirmed = None
        elif isinstance(error, ConnectionError):
            raise error
        elif not await resolve_launch(
            supervisor, state, await supervision_snapshot(supervisor.client)
        ):
            state.error += f"，无法确认启动操作：{launch.service}/{launch.key}"
            return
    if supervisor._launch_requested(state, launch.key):
        supervisor._schedule(state, failed=True)
    else:
        state.phase = "Stopped"
