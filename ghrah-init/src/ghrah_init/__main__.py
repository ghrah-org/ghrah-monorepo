# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""读取发行版启动清单并运行 Init。"""

import argparse
import asyncio
import signal
from pathlib import Path

from .manifest import load_manifest
from .runtime import emit, run_empty_system, run_system


async def _run(manifest: Path, control_socket: Path | None) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT)
    for signum in signals:
        loop.add_signal_handler(signum, stop.set)
    try:
        try:
            distribution = load_manifest(manifest)
        except (OSError, ValueError) as exc:
            emit("failed", phase="manifest", error=str(exc))
            return 1
        if not distribution.services and control_socket is None:
            return await run_empty_system(distribution.version, stop)
        return await run_system(distribution, stop, control_socket=control_socket)
    finally:
        for signum in signals:
            loop.remove_signal_handler(signum)


def main() -> int:
    """运行清单指定的系统，并返回退出状态。"""
    parser = argparse.ArgumentParser(description="启动 ghrah 发行版")
    parser.add_argument("--manifest", required=True, type=Path, help="发行版启动清单")
    parser.add_argument("--control-socket", type=Path, help="运行期管理套接字")
    arguments = parser.parse_args()
    return asyncio.run(_run(arguments.manifest, arguments.control_socket))


if __name__ == "__main__":
    raise SystemExit(main())
