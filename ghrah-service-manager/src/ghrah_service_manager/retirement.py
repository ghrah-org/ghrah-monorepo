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


async def remove(
    manager: ServiceManager, key: str, instance: Instance, *, final: bool = False
) -> None:
    """持有本服务操作锁，清理精确实例。未确认回收前保留图中记录。"""
    async with manager._lock:
        if manager._running.get(key) is not instance:
            return
        instance.phase = "stopping"
        instance.withdrawals.extend(manager._publications.retire(key, instance))
    await _withdraw_paths(manager, instance)
    errors = await withdraw_admissions(manager, instance)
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
        except (RemoteError, OSError) as exc:
            if not isinstance(exc, RemoteError) or exc.code != "STALE_REFERENCE":
                errors.append(str(exc) or type(exc).__name__)
        instance.status = instance.launch.check(
            await manager.client.kill(instance.domain_id), instance.domain_id
        )
    if not instance.status["reaped"]:
        raise RuntimeError(f"未确认服务退出：{key}")
    # 确认进程已退出后，登记不可能再提交。用同一域和原键取回已提交的根。
    if instance.registration_pending and instance.status.get("schemes"):
        record = await manager.client.register(
            instance.domain_id, manager.services[key].schemes, "initial"
        )
        instance.launch.check(record, instance.domain_id)
        instance.handles = record["scheme_handles"].copy()
        instance.registration_pending = False
    for name, handle in tuple(instance.handles.items()):
        if handle == manager.namespace:
            manager.namespace = None
            manager._publisher.handle = None
        try:
            await manager.client.close(handle)
        except (RemoteError, OSError) as exc:
            if not isinstance(exc, RemoteError) or exc.code != "INVALID_HANDLE":
                errors.append(str(exc) or type(exc).__name__)
                continue
        del instance.handles[name]
    withdrawal_failed = False
    if instance.withdrawals:
        results = await asyncio.gather(*instance.withdrawals, return_exceptions=True)
        instance.withdrawals.clear()
        for result in results:
            if result is not True:
                withdrawal_failed = True
                errors.append(f"发布撤回未确认：{key}，{result}")
    # 域已退出也不能遗忘仍可能生效的接纳，重试只撤未确认的步骤。
    if (
        instance.handles
        or instance.admissions
        or (manager.namespace is not None and instance.bound)
        or (withdrawal_failed and not final)
    ):
        raise RuntimeError("；".join(errors) or f"服务撤回未确认：{key}")
    async with manager._lock:
        manager._graph.detach(key, instance)
        if not withdrawal_failed:
            manager._reconciliation.exits.cleaned(instance.launch, instance.status)
    if errors:
        raise RuntimeError("；".join(errors))


async def shutdown(manager: ServiceManager, *, disconnected: bool = False) -> list[str]:
    """先阻止预留，唤醒所有作业，再按依赖顺序回收剩余实例。"""
    graph = manager._graph
    async with graph.lock:
        jobs = [intent.task for intent in graph.intents.values() if intent.task is not None]
        stops = graph.stops.copy()
        for key in tuple(graph.intents):
            graph.invalidate(key)
    if disconnected:
        for job in (*jobs, *stops.values()):
            job.cancel()
    results = await asyncio.gather(*stops.values(), *jobs, return_exceptions=True)
    if disconnected:
        # 连接已丢失，只结束本地等待。保留图和未确认的启动，不能宣称服务已停止。
        return []
    errors = [
        f"{key} 停止失败：{str(result) or type(result).__name__}"
        for key, result in zip(stops, results, strict=False)
        if isinstance(result, BaseException)
    ]
    # 已禁止新一轮对账，等待监督完成在途回执后再接管清理。
    async with manager._reconciliation.applying:
        try:
            stopped = await _finish(manager, errors)
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            if not errors:
                raise
            errors.append(f"关机对账失败：{str(exc) or type(exc).__name__}")
            raise RuntimeError("；".join(errors)) from exc
        if errors:
            raise RuntimeError("；".join(errors))
        return stopped


async def _finish(manager: ServiceManager, errors: list[str]) -> list[str]:
    graph = manager._graph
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
    # 先核实宿主是否仍在，避免把向已回收的域发起撤回误报为关机失败。
    await manager._publications.withdraw_all()
    stopped = []
    for key in graph.removal_order(set(manager._running)):
        try:
            async with graph.operation_lock(key):
                if instance := manager._running.get(key):
                    await remove(manager, key, instance, final=True)
                    stopped.append(key)
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            errors.append(f"{key}/{instance.domain_id} 撤回失败：{str(exc) or type(exc).__name__}")
    if manager._reconciliation.pending:
        requests = [item.request for item in manager._reconciliation.pending.values()]
        await asyncio.wait(requests, timeout=0.25)
        await manager._reconciliation.refresh()
        errors.extend(item.diagnostic() for item in manager._reconciliation.pending.values())
    try:
        await finish_timeouts(manager.client)
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        errors.append(f"超时待办核对失败：{str(exc) or type(exc).__name__}")
    # 仍有裁定的域由退出确认器拦截，其他已清理的域可以独立完成确认。
    await manager._reconciliation.exits.finish()
    return stopped
