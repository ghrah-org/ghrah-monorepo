# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""通过已核验安装代的运行描述启动或预检 Init。"""

import argparse
import asyncio
import signal
from pathlib import Path

from .manifest import Distribution
from .runtime import emit, run_system
from .runtime_plan import load_runtime_plan
from .service_policy import preflight


async def _run(distribution: Distribution, control_socket: Path | None) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT)
    for signum in signals:
        loop.add_signal_handler(signum, stop.set)
    try:
        return await run_system(distribution, stop, control_socket=control_socket)
    finally:
        for signum in signals:
            loop.remove_signal_handler(signum)


def main() -> int:
    """接收代内引导输入，返回明确的预检或运行回执。"""
    parser = argparse.ArgumentParser(description="ghrah 安装代内部引导")
    parser.add_argument("--runtime-plan", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--instance-root", type=Path, required=True)
    parser.add_argument("--control-socket", type=Path)
    parser.add_argument("--check", action="store_true", help="只读预检运行描述和实例开机策略")
    args = parser.parse_args()
    try:
        distribution = load_runtime_plan(
            args.runtime_plan, data_root=args.data_root, instance_root=args.instance_root
        )
        if args.check:
            preflight(distribution)
            return 0
    except (OSError, ValueError) as exc:
        if args.check:
            parser.exit(1, f"{exc}\n")
        emit("failed", phase="manifest", error=str(exc))
        return 1
    return asyncio.run(_run(distribution, args.control_socket))


if __name__ == "__main__":
    raise SystemExit(main())
