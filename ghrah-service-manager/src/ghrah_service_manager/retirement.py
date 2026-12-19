# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""实例的有序撤回与服务图关机。"""

import asyncio
from typing import TYPE_CHECKING

from ghrah_kernel.client import RemoteError
from ghrah_kernel.process_reconciliation import supervision_snapshot

from .activation import Instance, withdraw_admissions
from .bindings import PublicationConflictError
from .timeout_policy import finish_timeouts

if TYPE_CHECKING:
    from .services import ServiceManager


async def _withdraw_paths(manager: ServiceManager, instance: Instance) -> None:
    if manager._publisher.handle is None or instance.publication is None:
        return
    if instance.withdrawal is None:
        published = await manager._publisher.cancel(instance.publication)
        if not published:
            return
        instance.withdrawal = manager._publisher.batch(
            dict.fromkeys(published), revision=published, domain=instance.domain_id
        )
    try:
        await manager._publisher.commit(instance.withdrawal)
    except PublicationConflictError:
        # 原域和修订已失效，旧实例的清理不能撤回后来发布的入口。
        pass


async def remove(manager: ServiceManager, key: str, instance: Instance) -> None:
    """持有本服务操作锁，清理精确实例。未确认回收前保留图中记录。"""
    async with manager._lock:
        if manager._running.get(key) is not instance:
            return
        instance.phase = "stopping"
        instance.withdrawals.extend(manager._publications.retire(key, instance))
    await _withdraw_paths(manager, instance)
    errors = await withdraw_admissions(manager, key, instance)
    if manager.namespace is not None:
        for path, scope in reversed(instance.bound.copy()):
            try:
                await manager.client.call(
                    manager.namespace, "unbind", {"path": path, "scope": scope}
                )
            except (RuntimeError, OSError) as exc:
                errors.append(str(exc))
            else:
                instance.bound.remove((path, scope))
    if not instance.status["reaped"]:
        try:
            await manager.client.drain(instance.domain_id, timeout_ms=150)
        except RemoteError as exc:
            if exc.code != "STALE_REFERENCE":
                errors.append(str(exc))
        instance.status = instance.launch.check(
            await manager.client.kill(instance.domain_id), instance.domain_id
        )
    if not instance.status["reaped"]:
        raise RuntimeError(f"未确认服务退出：{key}")
    for name, handle in tuple(instance.handles.items()):
        if handle == manager.namespace:
            manager.namespace = None
            manager._publisher.handle = None
        try:
            await manager.client.close(handle)
        except RemoteError as exc:
            if exc.code != "INVALID_HANDLE":
                errors.append(str(exc))
                continue
        del instance.handles[name]
    if manager._reconciliation.exits.enabled and instance.withdrawals:
        results = await asyncio.gather(*instance.withdrawals, return_exceptions=True)
        if not all(result is True for result in results):
            errors.append(f"发布撤回未确认：{key}")
    # 域已退出也不能遗忘仍可能生效的接纳，重试只撤未确认的步骤。
    if instance.admissions or (manager.namespace is not None and instance.bound):
        raise RuntimeError("；".join(errors) or f"服务撤回未确认：{key}")
    async with manager._lock:
        manager._graph.detach(key, instance)
    if errors:
        raise RuntimeError("；".join(errors))
    manager._reconciliation.exits.cleaned(instance.launch, instance.status)


async def shutdown(manager: ServiceManager) -> list[str]:
    """先阻止预留，唤醒所有作业，再按依赖顺序回收剩余实例。"""
    graph = manager._graph
    async with graph.lock:
        graph.closing = True
        jobs = [intent.task for intent in graph.intents.values() if intent.task is not None]
        jobs.extend(graph.stops.values())
        for key in tuple(graph.intents):
            graph.invalidate(key)
    await asyncio.gather(*jobs, return_exceptions=True)
    # 已禁止新一轮对账，等待监督完成在途回执后再接管清理。
    async with manager._reconciliation.applying:
        return await _finish(manager)


async def _finish(manager: ServiceManager) -> list[str]:
    graph = manager._graph
    await manager._publications.close()
    if manager._reconciliation.pending:
        await manager._reconciliation.refresh()
    if manager._running:
        snapshot = await supervision_snapshot(manager.client)
        by_id = {domain["domain_id"]: domain for domain in snapshot["domains"]}
        for instance in manager._running.values():
            instance.status = instance.launch.check(by_id[instance.domain_id], instance.domain_id)
        root = manager._running.get(manager._names)
        if root is not None and root.status["reaped"]:
            manager.namespace = None
            manager._publisher.handle = None
    errors = []
    stopped = []
    for key in graph.removal_order(set(manager._running)):
        try:
            async with graph.serial[key]:
                if instance := manager._running.get(key):
                    await remove(manager, key, instance)
                    stopped.append(key)
        except (RuntimeError, OSError) as exc:
            errors.append(str(exc))
    if manager._reconciliation.pending:
        requests = [item.request for item in manager._reconciliation.pending.values()]
        await asyncio.wait(requests, timeout=0.25)
        await manager._reconciliation.refresh()
        errors.extend(item.diagnostic() for item in manager._reconciliation.pending.values())
    await finish_timeouts(manager.client)
    await manager._reconciliation.exits.finish()
    if errors:
        raise RuntimeError("；".join(errors))
    return stopped
