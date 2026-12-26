# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""通过已核验安装代的运行描述启动或预检 Init。"""

import argparse
import asyncio
import os
import signal
import sys
from contextlib import suppress
from pathlib import Path

from .agent_intents import preflight_agent_intents
from .manifest import Distribution
from .native_kernel import NativePlanError, identity
from .runtime import emit, run_system
from .runtime_plan import load_runtime_plan
from .service_policy import preflight


async def _watch_supervisor(stop: asyncio.Event) -> None:
    import _winapi
    import msvcrt

    handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    while True:
        try:
            _winapi.PeekNamedPipe(handle, 0)
        except OSError as exc:
            if exc.winerror not in {109, 232, 233}:
                raise
            stop.set()
            return
        await asyncio.sleep(0.05)


async def _run(distribution: Distribution, control_socket: str | None, watch_stdin: bool) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT)
    if os.name == "nt":
        signals += (signal.SIGBREAK,)
    previous_handlers = {}
    for signum in signals:
        if os.name == "nt":
            previous_handlers[signum] = signal.signal(
                signum, lambda *_args: loop.call_soon_threadsafe(stop.set)
            )
        else:
            loop.add_signal_handler(signum, stop.set)
    watcher = asyncio.create_task(_watch_supervisor(stop)) if watch_stdin else None
    try:
        return await run_system(distribution, stop, control_socket=control_socket)
    finally:
        if watcher is not None:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
        for signum in signals:
            if os.name == "nt":
                signal.signal(signum, previous_handlers[signum])
            else:
                loop.remove_signal_handler(signum)


def main() -> int:
    """接收代内引导输入，返回明确的预检或运行回执。"""
    parser = argparse.ArgumentParser(description="ghrah 安装代内部引导")
    parser.add_argument("--runtime-plan", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--instance-root", type=Path, required=True)
    parser.add_argument("--control-socket")
    parser.add_argument("--watch-stdin", action="store_true")
    parser.add_argument("--check", action="store_true", help="只读预检运行描述、开机策略和运行意图")
    args = parser.parse_args()
    if args.watch_stdin and os.name != "nt":
        parser.error("该监督通道仅供 Windows 使用")
    try:
        distribution = load_runtime_plan(
            args.runtime_plan, data_root=args.data_root, instance_root=args.instance_root
        )
        if args.check or os.name == "nt":
            preflight(distribution)
            if distribution.project_agents is not None:
                preflight_agent_intents(distribution.project_agents.data_dir)
        if args.check:
            return 0
    except (OSError, ValueError) as exc:
        if args.check:
            parser.exit(1, f"{exc}\n")
        expected = {"expected_kernel": identity()} if isinstance(exc, NativePlanError) else {}
        emit("failed", phase="manifest", error=str(exc), **expected)
        return 1
    return asyncio.run(_run(distribution, args.control_socket, args.watch_stdin))


if __name__ == "__main__":
    raise SystemExit(main())
