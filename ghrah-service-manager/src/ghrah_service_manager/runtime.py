# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""建立内核控制会话，发布系统就绪与退出结果。"""

import asyncio
import json
import os
import secrets
import sys
from collections.abc import Callable
from contextlib import AsyncExitStack, ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.mapping_contract import MAPPING_VERSION

from . import native_kernel
from .agent_control import configure, serve_agents
from .agent_intents import open_agent_intents
from .control import serve_control
from .kernel_entry import NativeKernelEntry
from .kernel_host import KernelProcess, handshake, launch_kernel
from .manifest import Distribution
from .service_policy import open_policy
from .services import ServiceManager


def emit(event: str, **details: object) -> None:
    """向调用者写入一条生命周期事件。"""
    print(json.dumps({"event": event, **details}, ensure_ascii=False), flush=True)


async def _wait_for_stop(
    stop: asyncio.Event,
    disconnected: asyncio.Event,
    process: KernelProcess,
    monitor: asyncio.Task[None] | None,
    *,
    boot: asyncio.Task[None] | None = None,
) -> None:
    exited = asyncio.create_task(process.wait())
    tasks = [exited, asyncio.create_task(stop.wait()), asyncio.create_task(disconnected.wait())]
    try:
        pending = [*tasks, *(task for task in (monitor, boot) if task is not None)]
        await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    # 清理等待者时，引导失败和停止信号可能在同一轮到达。
    if boot is not None and boot.done():
        if boot.cancelled():
            raise RuntimeError("引导任务提前取消")
        boot.result()
    _check_supervision(disconnected, process, monitor)
    if not exited.cancelled():
        raise RuntimeError(f"内核提前退出，退出码 {exited.result()}")


def _reason(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


def _check_supervision(
    disconnected: asyncio.Event,
    process: KernelProcess,
    monitor: asyncio.Task[None] | None,
) -> None:
    errors = []
    cause = None
    if monitor is not None and monitor.done():
        if not monitor.cancelled() and (exc := monitor.exception()) is not None:
            cause = exc
            errors.append(f"服务监督失败：{_reason(exc)}")
        else:
            errors.append("服务监督提前退出")
    if process.returncode is not None:
        errors.append(f"内核提前退出，退出码 {process.returncode}")
    if disconnected.is_set():
        errors.append("内核控制连接提前断开")
    if errors:
        raise RuntimeError("，".join(errors)) from cause


def _kernel_result(report: dict, exit_code: int) -> str:
    """只使用全量计数和回收结果，关机回执中的域样本可能被截断。"""
    if not isinstance(report, dict):
        raise RuntimeError("内核关机回执无效")
    clean, reaped = report.get("clean"), report.get("children_reaped")
    live = report.get("stats", {}).get("domains_live")
    detail = (
        f"内核退出码 {exit_code}，clean={str(clean).lower()}，"
        f"children_reaped={str(reaped).lower()}，域总数 {report.get('domain_count')}，存活域 {live}"
    )
    if (
        exit_code != 0
        or clean is not True
        or reaped is not True
        or report.get("unfinished") != []
        or type(live) is not int
        or live != 0
    ):
        raise RuntimeError(f"{detail}，未完成项 {report.get('unfinished')}")
    return detail


async def _end_monitor(manager: ServiceManager, monitor: asyncio.Task[None] | None) -> None:
    """先禁止新工作，允许监督完成已提交的超时裁定或退出确认。"""
    manager.begin_shutdown()
    if monitor is None:
        return
    try:
        async with asyncio.timeout(1):
            await manager.wait_for_reconciliation()
    except TimeoutError as exc:
        raise RuntimeError("关机等待在途监督结算超时") from exc
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
    if not monitor.cancelled() and (error := monitor.exception()) is not None:
        raise RuntimeError(f"服务监督失败：{_reason(error)}") from error


async def _close_system(
    manager: ServiceManager,
    client: KernelClient,
    process: KernelProcess,
    *,
    failure: Exception | None = None,
    verify_shutdown: Callable[[dict], None] | None = None,
) -> tuple[list[str], int]:
    """依次收束三层，前一层失败不能消耗后一层的预算或被其结果覆盖。"""
    manager.begin_shutdown()
    errors = [_reason(failure)] if failure is not None else []
    cancelled = None
    try:
        async with asyncio.timeout(1):
            await _drain_mapping(client)
    except asyncio.CancelledError as exc:
        cancelled = exc
    except Exception as exc:
        errors.append(f"共享映射排空失败：{_reason(exc)}")
    try:
        async with asyncio.timeout(4):
            stopped = await manager.shutdown()
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, asyncio.CancelledError):
            cancelled = exc
        manager_result = f"Manager 收尾失败：{_reason(exc)}"
        manager_failed = True
    else:
        manager_result = f"Manager 已停止 {stopped}"
        manager_failed = False
    try:
        async with asyncio.timeout(4):
            report = await client.shutdown(domain_order=[])
            exit_code = await process.wait()
        evidence = _kernel_result(report, exit_code)
        if verify_shutdown is not None:
            verify_shutdown(report)
    except Exception as exc:
        detail = "，".join([*errors, manager_result, f"内核关机失败：{_reason(exc)}"])
        raise RuntimeError(detail) from exc
    if cancelled is not None:
        raise cancelled
    if errors or manager_failed:
        raise RuntimeError("，".join([*errors, manager_result, evidence])) from failure
    return stopped, exit_code


def _recovery_evidence(root: Path) -> str:
    """控制回执丢失时只补记内核落盘的物理回收结果，不改写失败结论。"""
    try:
        report = json.loads((root / "kernel.json").read_text(encoding="utf-8"))
        live = report["stats"]["domains_live"]
        pending = len(report["unhandled_policy"])
        return f"内核最终记录 children_reaped={str(live == 0).lower()}，待裁定 {pending}"
    except OSError, ValueError, KeyError, TypeError:
        return "内核最终回收记录不可用"


async def _drain_mapping(client: KernelClient) -> None:
    if client.session.get("mapping_policy_version") != MAPPING_VERSION:
        return
    state = await client.configure_mapping("disable", drain_timeout_ms=500)
    while state["state"] == "draining":
        await asyncio.sleep(0.025)
        state = await client.mapping_policy_status()
    if state["state"] != "disabled":
        raise RuntimeError("共享映射尚未关闭接纳")


async def _reap_kernel(process: KernelProcess) -> None:
    try:
        await asyncio.wait_for(process.wait(), timeout=2)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await asyncio.wait_for(process.wait(), timeout=2)


async def run_system(
    distribution: Distribution, stop: asyncio.Event, *, control_socket: Path | str | None = None
) -> int:
    """运行发行版服务图并核对全局关闭回执。"""
    version = distribution.version
    entry = distribution.kernel
    diagnostics = {}
    credential = None
    client = None
    phase = "startup"
    process = None
    with ExitStack() as resources:
        try:
            if isinstance(entry, NativeKernelEntry):
                phase = "launch"
                diagnostics = {"expected_kernel": native_kernel.identity()}
                native_kernel.check_graph(distribution)
            policy = (
                resources.enter_context(open_policy(distribution))
                if distribution.policy_dir
                else None
            )
            root = Path(resources.enter_context(TemporaryDirectory(prefix="ghrah-manager-")))
            agent_socket: Path | str = root / "agents.sock"
            agent_token = None
            agent_policy = distribution.project_agents
            agent_intents = None
            if agent_policy is not None:
                if os.name == "nt":
                    from ghrah_kernel.windows_pipe import pipe_address

                    agent_socket = pipe_address()
                distribution, agent_token = configure(distribution, agent_socket)
                agent_intents = resources.enter_context(open_agent_intents(agent_policy.data_dir))
            configuration = root / "host.json"
            configuration.write_text(json.dumps(distribution.host), encoding="utf-8")
            credential = secrets.token_hex(16)
            process, rpc = await launch_kernel(
                resources, root, configuration, version, credential, kernel=distribution.kernel
            )
            if isinstance(entry, NativeKernelEntry):
                phase = "handshake"
            disconnected = asyncio.Event()
            rpc.failure_handler = disconnected.set
            client = KernelClient(rpc)
            try:
                await handshake(
                    distribution, process, client, credential, disconnected, diagnostics
                )
                if isinstance(entry, NativeKernelEntry):
                    phase = "boot"
                manager = ServiceManager(
                    client,
                    distribution.services,
                    agent_policy.template if agent_policy else None,
                    agent_intents,
                    distribution.names,
                    policy,
                )
                async with AsyncExitStack() as stack:
                    monitor = (
                        asyncio.create_task(manager.watch()) if distribution.services else None
                    )
                    failure = None
                    cancelled = None
                    try:
                        if agent_token:
                            await stack.enter_async_context(
                                serve_agents(agent_socket, agent_token, manager)
                            )
                        if not stop.is_set():
                            boot = asyncio.create_task(
                                manager.boot(
                                    policy.initial if policy else distribution.initial,
                                    agent_subject=agent_policy.subject if agent_policy else None,
                                )
                            )
                            try:
                                await _wait_for_stop(
                                    stop, disconnected, process, monitor, boot=boot
                                )
                            finally:
                                boot.cancel()
                                await asyncio.gather(boot, return_exceptions=True)
                        if control_socket is not None and not stop.is_set():
                            await stack.enter_async_context(serve_control(control_socket, manager))
                        services = None if stop.is_set() else await manager.snapshot()
                        if services is not None and not stop.is_set():
                            _check_supervision(disconnected, process, monitor)
                            phase = "running"
                            details = (
                                {"services": services.services} if distribution.services else {}
                            )
                            emit(
                                "ready",
                                version=version,
                                kernel_pid=process.pid,
                                service_count=services.count,
                                **diagnostics,
                                **details,
                            )
                            await _wait_for_stop(stop, disconnected, process, monitor)
                    except asyncio.CancelledError as exc:
                        # 调用者撤销等待也要履行已经接管的进程回收责任。
                        cancelled = exc
                    except Exception as exc:
                        failure = exc
                    finally:
                        try:
                            await _end_monitor(manager, monitor)
                        except Exception as exc:
                            if failure is None:
                                failure = exc
                            elif exc.__cause__ is None or exc.__cause__ is not failure.__cause__:
                                failure = RuntimeError(f"{_reason(failure)}，{_reason(exc)}")
                    if disconnected.is_set() or process.returncode is not None:
                        await manager.shutdown(disconnected=True)
                        raise failure or RuntimeError("内核或控制连接提前退出")
                    if failure is None:
                        phase = "shutdown"

                    def verify_shutdown(receipt: dict) -> None:
                        native_kernel.check_report(
                            root, process.pid, version, receipt, empty=not distribution.services
                        )
                        diagnostics.update(
                            clean=True,
                            children_reaped=True,
                            domains_live=0,
                            domain_count=receipt["domain_count"],
                        )

                    stopped, exit_code = await _close_system(
                        manager,
                        client,
                        process,
                        failure=failure,
                        verify_shutdown=verify_shutdown
                        if isinstance(entry, NativeKernelEntry)
                        else None,
                    )
                    if cancelled is not None:
                        raise cancelled
            finally:
                original = sys.exception()
                try:
                    await client.aclose()
                except Exception as exc:
                    if original is None:
                        raise
                    raise RuntimeError(
                        f"{_reason(original)}，关闭控制连接失败：{_reason(exc)}"
                    ) from exc
            details = {"services_stopped": stopped} if distribution.services else {}
            emit(
                "stopped",
                kernel_pid=process.pid,
                kernel_exit_code=exit_code,
                service_count=0,
                **diagnostics,
                **details,
            )
            return 0
        except asyncio.CancelledError:
            if process is not None and process.returncode is None:
                await _reap_kernel(process)
            raise
        except Exception as exc:
            error = _reason(exc)
            if process is not None:
                try:
                    await _reap_kernel(process)
                except (OSError, RuntimeError, TimeoutError) as cleanup_error:
                    error += f"，内核回收未确认：{_reason(cleanup_error)}"
                else:
                    if client is None or client.shutdown_report is None:
                        error += f"，{_recovery_evidence(root)}"
            emit(
                "failed",
                phase=phase,
                error=error.replace(credential, "[redacted]") if credential else error,
                **diagnostics,
                kernel_pid=process.pid if process else None,
                kernel_exit_code=process.returncode if process else None,
            )
            return 1
