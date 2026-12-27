# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""本次启动的资源计数。"""

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .runtime import Kernel


def stats(kernel: Kernel) -> dict:
    """当前在用对象和累计退出数分开计量，不扫描已确认历史。"""
    processes = kernel.processes
    reaped = sum(domain.reaped for domain in processes.domains.values())
    return {
        "kernel_pid": os.getpid(),
        "version": kernel.version,
        "domains_live": len(processes.domains) - reaped,
        "domains_reaped": len(processes.history) + reaped,
        "domains_unconfirmed": reaped - len(processes.retiring),
        "domains_confirmed": len(processes.history) + len(processes.retiring),
        "domain_records": len(processes.domains),
        "domain_history": len(processes.history),
        "spawn_keys": len(processes.spawn_keys),
        "connections": len(kernel._connections),
        "sessions": len(kernel.sessions),
        "enrollments": len(kernel.enrollments),
        "schemes": len(kernel.schemes),
        "sessions_active": sum(x.active for x in kernel.sessions.values()),
        "handles": sum(len(x.handles) for x in kernel.sessions.values()),
        "objects": len(kernel.objects),
        "invocations": len(kernel.invocations),
        "inflight": sum(not x.task.done() for x in kernel.invocations.values()),
        "reference_records": len(kernel.references.nodes),
        "revocation_tombstones": len(kernel.references.bases) + len(kernel.references.domains),
        "revocation_revision": kernel.references.revision,
        "rpc_dependencies": kernel.calls.dependencies.stats(),
        "rpc_control": vars(kernel.rpc_control).copy(),
        "late_replies": kernel.calls.late_replies,
        "pending_install_events": sum(
            x.events.qsize() for x in kernel.sessions.values() if x.active
        ),
        "event_records": len(kernel.events.records),
        "pending_subscriptions": len(kernel.events.pending),
        "queued_events": sum(len(x.queue) for x in kernel.events.records.values()),
        "channels": len(kernel.streams.records),
        **kernel.mappings.stats(),
        "pipe_fds": sum(
            (x.read_fd >= 0) + (x.write_fd >= 0) for x in kernel.streams.records.values()
        ),
        "io_waiters": sum(len(x.watchers) for x in kernel.streams.records.values()),
        "event_waiters": sum(x.waiting for x in kernel.events.records.values())
        + sum(x.waiting_events for x in kernel.sessions.values()),
        "event_record_waiters": sum(x.waiting for x in kernel.events.records.values()),
        "supervision_waiters": sum(x.waiting_supervision for x in kernel.sessions.values()),
        "pending_supervision_events": sum(
            x.supervision.qsize() for x in kernel.sessions.values() if x.active
        ),
        "policy_requests": len(kernel.policy_requests),
        "snapshot_views": sum(len(x.snapshot_views) for x in kernel.sessions.values()),
    }
